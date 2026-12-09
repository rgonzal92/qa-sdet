"""The plan lint and the dispatch gate (ADR 0013), one module. Each result is a plan_file.LintItem: its sentence,
whether the gate refuses on it, its source and its cases; a consumer selects by field, never by the words. The plan's
items, read once (`read`), are what the PostToolUse hook says when plan.json is written (`write_warnings`, each item's
`sentence`); the gate's refusal set is composed in one place (`refusals`), and `dispatch` refuses on it (`gate`) and
warns of the approval lint of its given cases (`approval_warnings`); `is_gated` says which plans are gated, and
`qa-mem plan-lint` reads both before the run approvals (`audit_summary`, `format_audit`). Each refusal the gate makes
is a warning the lint gave at write (tests/test_plan_lint.py pins it). The report repeats only the impact map's
warnings and `unknown_acs`."""

from __future__ import annotations

import re
from pathlib import Path

from . import (
    approvals,
    core,
    impact_map,
    md,
    plan_file,
    precheck,
    results,
    run_folder,
    safety_rules,
    saved_walk,
    windows,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable

    from .contracts import JsonObj, LintSource
    from .plan_file import LintItem

APPROVAL_LINT = ("approval", "rule")  # the sources approval_warnings says: plan-lint's APPROVAL & RULE WARNINGS


def mode_of(plan: JsonObj, routes: Iterable[str] | None = None) -> str:
    """The mode `dispatch` runs a plan in when not told: ticket for a ticket's plan; for an explore plan (plan_file.kind)
    explore, but a spot-check for a page (`routes`, the page and the route asked) that is none of its `targets`
    (plan_file.targets; ADR 0021: a page an exploration only spot-checks is never explored whole). Found by the
    2026-12-06 review: a secondary page dispatched without --mode spot-check was explored and stamped as visited. A
    plan that names no targets, or no `routes` (the plan as a whole), is explore."""
    if plan_file.kind(plan) != "explore":
        return "ticket"
    targets = plan_file.targets(plan)
    if routes is None or not targets or workspace.covers(targets, routes):
        return "explore"
    return "spot-check"


def is_gated(plan: JsonObj, mode: str | None = None) -> bool:
    """Whether `dispatch` gates the plan's cases (in `mode`, else mode_of): a ticketed run of a plan with cases (an
    analysis has none yet: impact_map.has_cases)."""
    return _ticketed(mode or mode_of(plan)) and impact_map.has_cases(plan)


def _ticketed(mode: str) -> bool:
    """Whether a run in `mode` belongs to a ticket (run_folder.MODES): the whole gate, not run approvals alone."""
    return bool((m := run_folder.mode(mode)) and m.ticketed)


def refusals(
    plan: JsonObj,
    run_dir: str | Path | None,
    given_ids: Iterable[str] | None = None,
    routes: Iterable[str] = (),
    mode: str | None = None,
    impact: impact_map.ImpactMap | None = None,
) -> list[LintItem]:
    """The dispatch gate's refusal set, composed here alone, for a dispatch in `mode` (else mode_of) of the cases
    `given_ids` (None: every case) on the page `routes` names, each item one that refuses. A gated plan (is_gated):
    each AC no case of its ticket covers, then the impact map's refusals (an uncovered affected location, a saved-walk
    route the plan leaves unaccounted, a saved walk that can't be read; `impact`, read here when not given), then its
    run approvals not yet decided for the cases given (approvals.for_cases, the answer the brief's MAY CHANGE reads
    too), then missing, failed or stale live checks (precheck.refusals), then a case citing an open question with no
    assumption. Any other run of a plan with run approvals, or of a plan or ticket plan: its run approvals and live
    checks alone (ADR 0013, amended 2026-12-06); else none."""
    gated = is_gated(plan, mode)
    if not gated and not approvals.present(plan) and plan_file.kind(plan) not in ("plan", "ticket"):
        return []
    approved = approvals.for_cases(plan, given_ids, routes, rules=safety_rules.read(run_dir)).refusals
    live = precheck.refusals(plan, run_dir, given_ids) if run_dir is not None else []
    if not gated:
        return approved + live
    impact = impact or impact_map.read(plan, None, run_dir)
    uncovered = uncovered_said(plan, results.merged_cases(plan, [], []), run_dir)
    unassumed = unassumed_question_refusals(plan, given_ids)
    return uncovered + [i for i in impact.lint if i.refuses] + approved + live + unassumed


CONDITIONAL_RE = re.compile(  # references/planning.md, Cases: no `if … otherwise`
    r"\bif\b[^.?!]{1,80}?\b(?:then|otherwise|becomes?|appears?|shows?|exists?|is\s+(?:enabled|disabled|visible"
    r"|present|available|shown|active|missing|absent))\b|\botherwise\b|\bif\s+(?:available|present|enabled"
    r"|applicable|needed|missing|possible|shown)\b",
    re.I,
)
WAIT_RE = re.compile(  # a wait for something only the app's own traffic or another user makes happen
    r"\bwait\s+for\b[^.?!]{0,60}?\b(?:live|background|subscription|websocket|ws|sse|push|real-?time|incoming"
    r"|spontaneous|next|new)\b|\b(?:when|once)\s+(?:an?\s+|the\s+)?(?:live|background|new|incoming|spontaneous)\s+"
    r"(?:event|update|message|alert|notification|alarm|signal)\s+(?:arrives?|fires?|occurs?|triggers?|appears?)\b",
    re.I,
)
UNVERIFIED_RE = re.compile(r"\bprecondition\s+unverified\b|\bunverified\s+precondition\b", re.I)
MAYBE_ABSENT_RE = re.compile(
    r"\b(?:if\s+(?:absent|missing|not\s+present|unavailable|none\s+exists?)|may\s+not\s+exist)\b", re.I
)
LIVE_PREREQ_RE = re.compile(  # prerequisite referencing live app state that precheck should verify
    r"\bno\b[^.;]{0,60}\b(?:scheduled|due|pending|running|active)\b"
    r"|\b(?:scheduled\s+(?:task|job|item|run|event|action)s?|during\s+(?:the\s+)?(?:approved\s+)?window)\b"
    r"|\b(?:license|protocol|capability|firmware|software\s+version)\b"
    r"|\b(?:at\s+least\s+one|count\s*>\s*0|belongs?\s+to|member\s+of|opted[- ]out)\b"
    r"|\b(?:active|existing|eligible|assigned|unassigned)\s+(?:alarm|alert|event|incident|task|job|schedule"
    r"|device|receiver|controller|unit|record|group|tenant|sensor|zone|node|peer|report|rule|item)s?\b"
    r"|\b(?:has|with)\s+(?:an?\s+|no\s+)?(?:active|existing|assigned|enabled|disabled|scheduled|eligible)\b",
    re.I,
)
IMPLICIT_LIVE_STEP_RE = re.compile(  # step implicitly depending on live state (not generic target selection)
    r"\bcompare\b[^.;]{0,60}\b(?:active|existing|live|current|historical|scheduled|alarm|alert|event|incident"
    r"|report|record|schedule|device|variant|baseline)s?\b"
    # `open` as the adjective only: after a word, never an order's (#178: `Open device qa-sdet-1` opens a page)
    r"|(?:\b(?:active|triggered|firing|scheduled|due|opted[- ]out|eligible|assigned|unassigned|licensed|unlicensed)"
    r"|(?<=\w\s)(?<!\bthen\s)(?<!\band\s)(?<!\bto\s)open)\s+(?:alarm|alert|event|incident|task|job|schedule|device"
    r"|receiver|controller|unit|record|group|tenant|sensor|zone|node|peer|report|rule|item)s?\b"
    r"|\b(?:requires?|needs?|must\s+have)\s+(?:an?\s+|at\s+least\s+one\s+)?(?:active|existing|live|scheduled"
    r"|eligible|assigned|opted[- ]out|open)\b"
    r"|\b(?:protocol|capability|license|firmware)\b[^.;]{0,40}\b(?:off|on|enabled|disabled|supported|unsupported"
    r"|v?\d|device|tenant)\b",
    re.I,
)
PARAM_CHECK_RE = re.compile(  # an approval parameter that reads like a live check rather than a chosen parameter
    r"\b(?:confirm|verify|ensure(?:\s+no|\s+that)?|check\s+(?:that|no|if|whether)|make\s+sure)\b",
    re.I,
)
# an approval parameter that says what the run does around its change (the baseline it records before, the cleanup
# after): it may say `confirm` or `verify` and is still no live check, which precheck can only read before the run
RUN_STEP_PARAM_RE = re.compile(r"baseline|clean[-_ ]?up|restor|rollback|revert|teardown", re.I)
FALLBACK_ELIGIBLE_RE = re.compile(  # a fallback picking an eligible/available record without eligibility live_checks
    r"\b(?:eligible|available|matching|suitable|compatible|any\s+(?:other\s+)?(?:device|record|receiver"
    r"|controller|unit|alarm|group|tenant))\b",
    re.I,
)
NOUNS = (
    r"(device|receiver|unit|controller|signal|variant|record|schedule|alarm|group|tenant|agency|site|account|user"
    r"|profile|zone|vehicle|sensor|node|peer|endpoint)"
)
SECONDARY_RE = re.compile(  # a second record of a kind: the test data names one, or none
    rf"\b(?:second|another|other|different|additional|multiple|compare\s+(?:with|against|two))\s+(?:existing\s+"
    rf"|approved\s+|enabled\s+|standalone\s+)?{NOUNS}s?\b",
    re.I,
)
PICK_RE = re.compile(  # a record the run would pick itself
    rf"\b(?:an?\s+existing|any|another|other|second|a\s+different)\s+(?:(?:existing|approved|enabled|standalone)\s+)?"
    rf"{NOUNS}s?\b",
    re.I,
)
SECOND_WORD_RE = re.compile(r"\b(?:second|two|compare\w*|variants?)\b", re.I)  # test data that plans for a second one
FIXTURE_RE = re.compile(r"qa-sdet-[\w-]*\w")
# qa-rules.md read by kind (ADR 0007, safety_rules): each rule check below runs only when a rule line declares its kind,
# and a warning names that kind and its line, never the rule's words (they would reach the plugin log)
CLOCK_RE = re.compile(r"\b\d{1,2}:\d{2}\s*(?:to|[-–—]|through)\s*\d{1,2}:\d{2}\b", re.I)  # a clock window a step sets
STEP_KINDS = {  # how a cleaned step does each of safety_rules.ACTION_KINDS (a rule line's names for them are there)
    "deactivate or disable": r"\b(?:deactivate|disable)\b|\bset\s+enabled\s+to\s+off\b|\bturn\s+off\b",
    "export": r"\bexport(?:s|ed|ing)?\b",
    "outbound email, SMS or notification": (
        r"\bsend\s+(?:an?\s+|the\s+)?(?:email|e-mail|sms|text|notification|alert|message)s?\b"
    ),
    "sync": r"\b(?:resync|synchronize|sync)\b",
    # a rule line's own reading of it: a quick, device or control command too (#173: only `live command` was known)
    "live command": safety_rules.ACTION_KINDS["live command"],
    "delete or remove": r"\b(?:delete|remove)\b",
    safety_rules.FORM_KIND: approvals.OPEN_EDIT_FORM_RE.pattern,  # read from the steps as written (_has_kind)
}


@core.record
class CaseRead:
    """One case as the approval lint reads it (_case_read): its words and what covers them."""

    id: str
    title: str
    steps: list[str]  # as written
    acts: list[str]  # each step as _actions leaves it: what it does, its titles, reads and checks dropped
    prereqs: list[str]  # its prerequisites, each a text
    named: bool  # a needed approval names it
    has_live_checks: bool  # the case declares at least one valid read-only live_check
    test_data: str  # its ticket's test data, as one line


def _cited(kinds: safety_rules.RuleKinds, mark: str) -> str:
    """` line 9` or ` lines 9, 27`: where qa-rules.md turned the check `mark` on, for the warning that names the rule
    (the reader checks that line says so: a rule the lint misread is reworded, never obeyed)."""
    at = [str(n) for n, marks in kinds.read.items() if mark in marks]
    return f" line{'s' * (len(at) > 1)} {', '.join(at)}" if at else ""


def _write_cue(case: CaseRead, allowed: list[str]) -> str:
    """The first change a case's steps make, as written (lower case), or ''; none of the kinds qa-rules.md lets the run
    do without approval (`allowed`, safety_rules.RuleKinds). A create/edit form opened and cancelled is no change
    (approvals.write_cue): only a rule that gates or bans opening one names it (safety_rules.FORM_KIND)."""
    return approvals.write_cue(case.steps, [STEP_KINDS[a] for a in allowed])


def _open_form_cue(case: CaseRead) -> str:
    """Opening a create/edit form or dialog, or typing in one the case then cancels: free unless a rule names it."""
    if hit := approvals.open_edit_form_cue(case.steps):
        return hit
    if any(approvals.CANCEL_RE.search(s) for s in case.steps):
        for act in case.acts:
            for m in approvals.WRITE_STEP_RE.finditer(act):
                cue = " ".join(m.group(0).lower().split())
                if cue in approvals.SOFT_WRITES or cue.startswith("add "):
                    return cue
    return ""


def _case_acts(case: CaseRead, kinds: safety_rules.RuleKinds) -> bool:
    """Whether `case` mutates data (as opposed to pure read-only inspection), beyond what qa-rules.md lets the run do
    without approval, or opens a create/edit form where a rule gates or bans that."""
    formed = safety_rules.FORM_KIND in kinds.gated + kinds.banned and _open_form_cue(case)
    return bool(_write_cue(case, kinds.allowed) or formed or _prereq_cue(case))


def _has_kind(case: CaseRead, label: str) -> bool:
    """Whether a step of `case` is of the rule-gated kind `label`."""
    if label == safety_rules.FORM_KIND:
        return bool(_open_form_cue(case))
    return bool(re.search(STEP_KINDS[label], " ; ".join(case.acts), re.I))


def _prereq_cue(case: CaseRead) -> str:
    """A prerequisite that is an order (`Setup: create record qa-sdet-1`, `Create zone 7`), not a state the case finds
    (`Role: editor`, `Record exists`, `Setup: zone 7 exists`): the first, as written, or ''. The explorer never does
    what a prerequisite says (found in the fixture runs: `Setup: save zone ...` there left its case BLOCKED)."""
    return approvals.prereq_cue(case.prereqs)


def _has_valid_live_checks(c: JsonObj) -> bool:
    raw = c.get("live_checks")
    return isinstance(raw, list) and any(
        isinstance(x, dict)
        and workspace.flat(x.get("route"))
        and workspace.flat(x.get("check"))
        and workspace.flat(x.get("expect"))
        for x in raw
    )


def _case_read(c: JsonObj, items: list[approvals.ApprovalItem], tickets: list[JsonObj]) -> CaseRead:
    """Case `c` as the approval lint reads it: `items` are the plan's needed approvals, `tickets` its tickets (a case
    naming no ticket is the one ticket's, in a plan of one)."""
    cid = workspace.flat(c.get("id"))
    mine = [i for i in items if cid in i.cases]
    key = _ticket_of(c)
    own = [t for t in tickets if plan_file.key(t) == key] if key else tickets if len(tickets) == 1 else []
    data = [x for t in own for x in _test_data_of(t)]
    steps = plan_file.texts(c.get("steps"))
    return CaseRead(
        id=cid,
        title=plan_file.text(c.get("title")),
        steps=steps,
        acts=[approvals.step_acts(s) for s in steps],
        prereqs=plan_file.texts(c.get("prerequisites")),
        named=bool(mine),
        has_live_checks=_has_valid_live_checks(c),
        test_data="; ".join(data),
    )


def _test_data_of(ticket: JsonObj) -> list[str]:
    """A ticket's `plan.test_data`, each a text: the records, roles and tenants its cases use (GLOSSARY: Test data)."""
    own = ticket.get("plan")
    return plan_file.texts(own.get("test_data") if isinstance(own, dict) else None)


def _fallback(item: approvals.ApprovalItem) -> bool:
    """Whether a needed approval says how to choose its record when the named one is absent (`parameters.fallback`)."""
    return any(k.strip().lower() == "fallback" and not approvals.is_placeholder(v) for k, v in item.parameters.items())


def _names(test_data: str, noun: str) -> bool:
    """Whether a ticket's test data names a record of kind `noun` (singular or plural), or plans for a second one."""
    return bool(re.search(rf"\b{re.escape(noun)}s?\b", test_data, re.I) or SECOND_WORD_RE.search(test_data))


def _rule_warnings(case: CaseRead, kinds: safety_rules.RuleKinds) -> tuple[list[LintItem], set[str]]:
    """What qa-rules.md's kinds of rule (safety_rules.parse) say of a case, and the generic checks a sharper one replaces
    (`write`, `secondary`). A clock window and a banned action are named even under an approval: no approval allows
    what a rule bans, and a window a rule limits is wrong even in an unsaved preview."""
    out: list[str] = []
    sharper: set[str] = set()
    said = " ; ".join(case.steps + case.prereqs)
    if kinds.clock and (m := CLOCK_RE.search(said)) and not windows.is_non_due_saved_record_change(said):
        out.append(
            f"{case.id} uses a clock window ({m.group(0)}), and a safety rule (qa-rules.md{_cited(kinds, 'clock limit')}) limits time windows: check "
            "the window it allows before the run, even for an unsaved preview"
        )
    for label in kinds.banned:
        if _has_kind(case, label):
            sharper.add("write")  # "add a needed approval" would contradict it
            out.append(
                f"{case.id} has a step of a kind a safety rule (qa-rules.md{_cited(kinds, 'banned: ' + label)}) bans ({label}): no approval allows it; "
                "check the rule, then drop the step or make it an out_of_scope item"
            )
    for label in [] if case.named else kinds.gated:
        if _has_kind(case, label):
            sharper.add("write")
            out.append(
                f"{case.id} has a step of a kind a safety rule (qa-rules.md{_cited(kinds, 'gated: ' + label)}) allows only with approval ({label}): add "
                f"a needed approval naming {case.id} with every parameter the rule asks for (references/planning.md, "
                "Needed approvals)"
            )
    if (
        kinds.one_target
        and not case.named
        and (_case_acts(case, kinds) or kinds.view_ban)
        and (m := PICK_RE.search(said))
        and not _names(case.test_data, m.group(1))
    ):
        sharper.add("secondary")
        kind_hint = "an `operational` or `data_change` needed approval" if not kinds.view_ban else "a needed approval"
        out.append(
            f"{case.id} picks {' '.join(m.group(0).lower().split())}, and a safety rule (qa-rules.md{_cited(kinds, 'one target')}) keeps actions on "
            f"a default target: name it in its ticket's `test_data`, or add {kind_hint} naming {case.id}"
        )
    return _of(case.id, "rule", out), sharper


def _of(cid: str, source: LintSource, said: list[str]) -> list[LintItem]:
    """Sentences about the case `cid` ('' for none), as items of `source`."""
    return [plan_file.LintItem(x, source, cases=(cid,) if cid else ()) for x in said]


def _one(cid: object, source: LintSource, said: str) -> LintItem:
    """A sentence about the case whose id is `cid` (none: about no case), as an item of `source`."""
    return _of(core.as_text(cid).strip(), source, [said])[0]


def _case_warnings_of(case: CaseRead, kinds: safety_rules.RuleKinds) -> list[LintItem]:
    """The approval lint's warnings for one case: what it changes or picks that no needed approval or test data names,
    a conditional step or a passive wait, an unverified precondition with no fallback decided, and its rules' kinds."""
    ruled, sharper = _rule_warnings(case, kinds)
    out: list[str] = []
    cid = case.id
    if not case.named and "write" not in sharper:
        cue = _write_cue(case, kinds.allowed)
        soft = cue in approvals.SOFT_WRITES or cue.startswith("add ")
        if soft and approvals.open_edit_form_cue(case.steps) and not any(map(approvals.COMMIT_RE.search, case.acts)):
            out.append(  # the form is free once a step leaves it: say that, never ask the user for it
                f"{cid} opens a create or edit form ({cue}) that no step leaves: end the case with a step that "
                f"cancels or closes it without saving, which needs no approval; if it saves a change, add a needed "
                f"approval naming {cid} (references/planning.md, Needed approvals)"
            )
        elif cue:
            out.append(
                f"{cid}'s steps change data ({cue}): if they do, add a needed approval naming {cid} "
                "(references/planning.md, Needed approvals)"
            )
        if cue := _prereq_cue(case):
            out.append(
                f"{cid}'s prerequisites change data ({cue}): a prerequisite is what exists before the case; make it a "
                f"setup step with a needed approval naming {cid} (references/planning.md, Needed approvals)"
            )
    if m := next(filter(None, map(CONDITIONAL_RE.search, case.steps)), None):
        out.append(
            f"{cid} has a conditional step ({core.short(m.group(0), 40)}): the explorer can't choose a branch; write "
            "one case per branch, or an out_of_scope item for a step this run can't do (references/planning.md, Cases)"
        )
    wait = next(filter(None, map(WAIT_RE.search, case.steps)), None)
    if wait and not case.named and not any("setup:" in s.lower() for s in case.steps):
        out.append(
            f"{cid} waits for something nothing in the run makes happen ({core.short(wait.group(0), 40)}): add a "
            f"setup step that triggers it, with a needed approval naming {cid}, or make it an out_of_scope item"
        )
    unverified = any(UNVERIFIED_RE.search(s) for s in [case.title, *case.steps, *case.prereqs])
    unverified = unverified or any(MAYBE_ABSENT_RE.search(p) for p in case.prereqs)
    if unverified and not case.has_live_checks:
        out.append(
            f"{cid} rests on an unverified precondition (an approval covers the action, not the live state): add a "
            "read-only `live_checks` entry so precheck verifies it before approvals are asked, or accept BLOCKED "
            f"({approvals.DOC})"
        )
    elif not case.has_live_checks:
        if hit := next(filter(None, map(LIVE_PREREQ_RE.search, case.prereqs)), None):
            out.append(
                f"{cid}'s prerequisites reference live state ({core.short(hit.group(0), 50)}) with no `live_checks`: "
                "add a read-only `live_checks` entry so precheck verifies it before approvals (references/planning.md, "
                "Live checks)"
            )
        else:
            non_setup = [
                s for s in case.steps if not (s.lstrip().lower().startswith("setup:") and FIXTURE_RE.search(s))
            ]
            if hit := next(filter(None, map(IMPLICIT_LIVE_STEP_RE.search, non_setup)), None):
                out.append(
                    f"{cid}'s steps implicitly depend on live data ({core.short(hit.group(0), 50)}) with no "
                    "`live_checks`: add a read-only `live_checks` entry so precheck verifies it exists before "
                    "approvals (references/planning.md, Live checks)"
                )
    said = " ; ".join(case.steps + case.prereqs)
    m = (
        None
        if case.named or "secondary" in sharper or not (_case_acts(case, kinds) or kinds.view_ban)
        else SECONDARY_RE.search(said)
    )
    if m and not _names(case.test_data, m.group(1)):
        out.append(
            f"{cid} acts on {' '.join(m.group(0).lower().split())}, which its ticket's `test_data` doesn't name: add "
            f"it there, or an `operational`/`data_change` needed approval naming {cid} if the rules restrict it"
        )
    return ruled + _of(cid, "approval", out)


_FOCUS_STOP_RE = re.compile(
    r"\b(?:stop|abort|block|halt|cancel|refuse|do\s+not\s+proceed|don'?t\s+proceed|only\s+proceed)\s+"
    r"(?:if|unless|when|whenever|on)\s+([^.;\n]{3,120})"
    r"|\b(rule\s+out\s+[^.;\n]{3,80})",
    re.I,
)
_FOCUS_STOP_WORDS = frozenset(
    "stop abort block halt cancel refuse proceed only unless when whenever there any the and for with that this "
    "from have must has are not before after into onto over rule out check verify confirm ensure would could "
    "should might may being been".split()
)


def focus_warnings(focus: str | None, rules: str = "") -> list[str]:
    """Warning-only check for `dispatch --focus`: flags stop/abort/block directives not backed by a `qa-rules.md`
    line so a coordinator does not invent extra stop conditions that block an approved action."""
    text = workspace.flat(focus)
    if not text:
        return []
    rule_lines = [workspace.flat(plain).lower() for _, plain in safety_rules.lines(rules)]
    out: list[str] = []
    for m in _FOCUS_STOP_RE.finditer(text):
        phrase = workspace.flat(m.group(0))
        clause = workspace.flat(m.group(1) or m.group(2) or "")
        words = list(
            dict.fromkeys(
                w for w in re.findall(r"[a-z0-9]+", clause.lower()) if len(w) >= 4 and w not in _FOCUS_STOP_WORDS
            )
        )
        need = min(2, len(words))
        backed = (
            any(sum(1 for w in words if w in rl) >= need for rl in rule_lines)
            if words
            else any(phrase.lower() in rl for rl in rule_lines)
        )
        if not backed:
            out.append(
                f"--focus adds a stop condition ({core.short(phrase, 80)!r}) not backed by qa-rules.md: "
                "`--focus` is a charter only; remove unbacked stop conditions so the explorer does not block an "
                "approved action"
            )
    return out


def _item_warnings(
    item: approvals.ApprovalItem,
    cases_with_checks: set[str] | None = None,
    case_texts: dict[str, str] | None = None,
) -> list[str]:
    """What a needed approval's target and parameters say to the plan lint, each a sentence: missing/placeholder/vague
    target, check-like parameters that belong in `live_checks`, eligible-record fallbacks with no `live_checks`,
    short time windows (< 5 min), unnecessary window parameters on saved-record changes, and a live device effect whose
    case reads no live state first."""
    out: list[str] = []
    if item.status != "approved" and not item.target:
        out.append(f"{item.id} has no `target`: name the record, device, tenant or page")
    elif item.status != "approved" and approvals.is_placeholder(item.target):
        out.append(
            f"{item.id} has placeholder `target` ({core.short(item.target, 40)}): name the concrete record, device, "
            "tenant or page"
        )
    elif item.status != "declined" and approvals.is_vague_target(item.target) and not _fallback(item):
        out.append(
            f"{item.id} has a vague `target` ({core.short(item.target, 60)}): name a concrete record or ID, or "
            "confirm a fallback selection rule in `parameters` (`fallback`) before running"
        )
    have_checks = cases_with_checks if cases_with_checks is not None else set()
    ctexts = case_texts or {}
    item_blob = " ".join(x for x in (item.summary, item.target, *(ctexts.get(cid, "") for cid in item.cases)) if x)
    saved_only = windows.is_non_due_saved_record_change(item_blob)
    for k, v in item.parameters.items():
        if not RUN_STEP_PARAM_RE.search(k) and (PARAM_CHECK_RE.search(k) or PARAM_CHECK_RE.search(v)):
            out.append(
                f"{item.id} parameter `{k}` reads like a live check ({core.short(v or k, 60)}): move it into the "
                "case's `live_checks` so precheck verifies it before approvals are asked"
            )
        if item.status != "declined" and windows.is_window_param(k):
            if saved_only:
                out.append(
                    f"{item.id} is a saved-record change (not a live device effect) and needs no `{k}` parameter: "
                    "drop it instead of asking the user for a time window"
                )
            elif not approvals.is_placeholder(v) and (short_warn := windows.short_window_warning(v)):
                out.append(
                    f"{item.id} parameter `{k}` {short_warn}; widen it to at least {windows.MIN_WINDOW_MINUTES} min"
                )
        if (
            item.status != "declined"
            and k.strip().lower() == "fallback"
            and not approvals.is_placeholder(v)
            and FALLBACK_ELIGIBLE_RE.search(v)
        ):
            missing = [cid for cid in item.cases if cid not in have_checks]
            if missing or (not item.cases and not have_checks):
                who = ", ".join(missing) if missing else "its cases"
                out.append(
                    f"{item.id} fallback picks an eligible record ({core.short(v, 60)}) without `live_checks` on "
                    f"{who}: state the eligibility criteria as `live_checks` so precheck verifies an eligible record "
                    "exists before approvals"
                )
    unread = [cid for cid in item.cases if cid not in have_checks]
    if item.status != "declined" and unread and windows.is_live_device_effect(f"{item.summary} {item.target}"):
        out.append(
            f"{item.id} is a live device effect and {', '.join(unread)} has no `live_checks`: add a read-only one for "
            "the state the action starts from and for each record it names, on the page that sets that record up, so "
            "precheck reads them before approvals are asked (references/planning.md, Live checks)"
        )
    return out


def approval_warnings(
    plan: JsonObj, run_dir: str | Path | None = None, given_ids: Iterable[str] | None = None
) -> list[LintItem]:
    """The plan lint's run-approval items (APPROVAL_LINT) for a plan or ticket plan with cases, or an explore plan with
    `approvals`: on a ticket or explore plan, what the gate will refuse some dispatch for (approvals.standing_refusals:
    the items that refuse); on a plan, a missing block or a decision planning made for the user; on all, what the block
    can't be read as, an item naming an unknown case or none (on an explore plan of several pages: no case and no
    route), an item with no, a placeholder or a vague target, and each case's own (_case_warnings_of): with `run_dir`,
    its project's qa-rules.md's kinds of rule too (safety_rules.read). `given_ids`: only those cases' and the items'
    naming one of them or none (dispatch's warnings, _in_scope); else the whole plan."""
    kind = plan_file.kind(plan)
    explore = kind == "explore" and approvals.present(plan)
    if not explore and (kind not in ("plan", "ticket") or not impact_map.has_cases(plan)):
        return []
    a = approvals.read(plan)
    rules = safety_rules.read(run_dir)
    if explore or kind == "ticket":
        refused = (
            "its run until the user's decision is recorded"
            if explore
            else "the plan until the run records the user's decision (qa-plan never sets it)"
        )
        out = [core.replace(r, refused=refused) for r in approvals.standing_refusals(plan, rules)]
    elif not a.present:
        out = _of("", "approval", ['`approvals` is missing: record each needed approval of the cases, `"reviewed": '
                                   'false` and every item `"status": "pending"` (references/planning.md, Needed '
                                   'approvals)'])  # fmt: skip
    else:
        decided = [i.id for i in a.items if i.status in approvals.DECIDED]
        out = _of("", "approval", [
            f"{what}: planning never approves; the run asks the user (leave `reviewed` false and every item pending)"
            for what in (["`approvals.reviewed` is true"] if a.reviewed else []) + [f"{x} is decided" for x in decided]
        ])  # fmt: skip
    out += _of("", "approval", [f"`approvals`: {m}" if m.startswith("`") else m for m in a.malformed])
    cases = plan_file.entries(plan, "cases")
    have = {workspace.flat(c.get("id")) for c in cases}
    cases_with_checks = {workspace.flat(c.get("id")) for c in cases if _has_valid_live_checks(c)}
    case_texts = {
        cid: " ".join(plan_file.text(c.get(f)) for f in ("title", "prerequisites", "steps"))
        for c in cases
        if (cid := workspace.flat(c.get("id")))
    }
    pages = {
        core.norm_route(x.get("route")) for x in [*cases, *plan_file.entries(plan, "impact_map")] if x.get("route")
    } | {
        core.norm_route(t) for t in plan_file.targets(plan)
    }  # found by audit: a batch with no case yet has its targets
    for i in a.items:
        said = [f"{i.id} names {c}, which no case has" for c in i.cases if c not in have]
        if not explore:
            said += [f"{i.id} names no case: list the cases that need it"] if not i.cases else []
        elif not i.cases and not i.routes and len(pages) > 1:
            said.append(f"{i.id} names no case or route: on a plan of several pages it reaches every page's brief")
        if approvals.is_read_only_target_scope(i, plan, rules):
            said.append(
                f"{i.id} uses retired `target_scope` for read-only cases ({', '.join(i.cases) or 'all'}): reads need "
                "no approval (dispatch auto-drops this item; remove it from `approvals.items`)"
            )
        else:
            said += _item_warnings(i, cases_with_checks, case_texts)
        out += [plan_file.LintItem(x, "approval", cases=tuple(i.cases)) for x in said]
    tickets = plan_file.tickets(plan)
    for c in cases:
        case = _case_read(c, a.items, tickets)
        if not case.id:
            continue
        out += _case_warnings_of(case, rules)
        for name in dict.fromkeys(FIXTURE_RE.findall(plan_file.text(c.get("prerequisites")))):
            tok = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])")
            if any(tok.search(step) and _CREATE_STEP_RE.search(step) for step in case.steps):
                out += _of(case.id, "approval", [
                    f"{case.id} lists {name} under `prerequisites` and creates it in its steps: prerequisites are what "
                    "exists before the case; drop it there"
                ])  # fmt: skip
    return out if given_ids is None else [i for i in out if _in_scope(i, set(given_ids))]


def _in_scope(item: LintItem, ids: set[str]) -> bool:
    """Whether an approval-lint item is one of a dispatch of the cases `ids`: a case's of them, a needed approval's
    naming one of them or none, and the plan's own (its refusals stay the whole plan's: what some dispatch refuses)."""
    return item.refuses or not item.cases or bool(ids & set(item.cases))


def gate(
    plan: JsonObj, run: Path, mode: str, given_ids: Iterable[str] | None = None, routes: Iterable[str] = ()
) -> None:
    """The dispatch gate (ADR 0013), for `dispatch` in `mode` of the cases `given_ids` (None: every case) on the page
    `routes` names: BadInput for an analysis run as a ticket run (no cases yet), else naming each refusal that keeps a
    gated plan's cases from running. A plan made before the finder (no saved walk) is gated on its ACs and entries
    only, and told so. An explore or spot-check run is gated on the plan's run approvals alone, when it has them."""
    if run_folder.is_precheck(mode):
        return
    if _ticketed(mode) and not impact_map.has_cases(plan):
        raise core.BadInput(
            "dispatch: plan.json reads as kind 'analysis' (no test cases yet); run /qa-sdet:qa-plan first"
        )
    m = impact_map.read(plan, None, run) if is_gated(plan, mode) else None
    said = [i.text for i in refusals(plan, run, given_ids, routes, mode, m)]
    if not said:
        # the clock last, and at dispatch only: the plan lint, written by day for a night run, must not refuse it
        if timed := precheck.time_refusals(plan, run, given_ids, routes):
            raise core.BadInput("dispatch: not now:\n" + "\n".join(f"- {i.text}" for i in timed))
        return
    if m is None:
        raise core.BadInput(
            f"dispatch: {run_folder.plan(run)} is not reconciled: record the user's decision on each needed "
            f"approval and live precheck of this page ({approvals.DOC}), then dispatch again:\n"
            + "\n".join(f"- {g}" for g in said)
        )
    raise core.BadInput(
        f"dispatch: {run_folder.plan(run)} is not reconciled: give each gap a case, an exclusion_reason or a "
        "source_analysis.ruled_out entry (references/planning.md), and each needed approval the user's decision "
        f"({approvals.DOC}), then dispatch again:\n"
        + "\n".join(f"- {g}" for g in said)
        + (
            f"\nno saved consumer finder output ({run_folder.consumers(run).relative_to(run)}): its routes are not "
            "checked here, and "
            "REPORT.md lists the missing output as a discovery gap"
            if m.unchecked
            else ""
        )
    )


def write_warnings(doc: object, run_dir: str | Path) -> list[str]:
    """The plan lint as the PostToolUse hook says it for a plan.json just written in run folder `run_dir` (`doc`, its
    parsed JSON): each of its items (read) as a sentence."""
    return [sentence(i) for i in read(doc, run_dir)]


def sentence(item: LintItem) -> str:
    """A plan-lint item as the plan hook says it: its sentence, then `: dispatch refuses` and what for a refusal the
    hook words as one (`refused`), then a full stop unless the hook says it as written (`stop`)."""
    said = item.text + (f": dispatch refuses {item.refused}" if item.refused else "")
    return said + "." if item.stop else said


def read(doc: object, run_dir: str | Path) -> list[LintItem]:
    """The plan lint's one read of a plan.json written in run folder `run_dir` (`doc`, its parsed JSON), in the order
    the plan hook says them: the merged cases' problems, a `may_change` the brief can't read or cuts, an exploration's
    missing targets and page-less `may_change`, the approval lint (approval_warnings), the live checks' shape, the
    impact map's, the plan's shape, what the dispatch gate will refuse of the ACs and questions, the ACs' fidelity to
    the ticket, a case naming an AC its ticket lacks, code names in the words a report shows people, and the quality
    warnings. Its items that refuse are some of the gate's refusals (refusals: all of them, for one dispatch)."""
    merged: list[str] = []
    cases = results.merged_cases(doc if isinstance(doc, dict) else {}, [], merged)
    said = [plan_file.LintItem(w, "quality", stop=False) for w in merged]
    if not isinstance(doc, dict):
        return said
    plain: list[str] = []  # each a sentence that ends itself
    if approvals.may_change_unreadable(doc):  # an approval the tool can't read approves nothing
        plain.append(
            "`may_change` must be a list of plain lines, one change the user approved each (no `none`, no "
            "number, no object): the brief says MAY CHANGE: nothing for what it can't read."
        )
    plain += _may_change_cut(doc)
    if plan_file.kind(doc) == "explore" and impact_map.has_cases(doc) and not plan_file.targets(doc):
        plain.append(  # found by audit: a plan rewritten without them explored every secondary page whole
            "`targets` names none of this exploration's target pages (a list of their routes, as `qa-mem rundir "
            "--init-explore` wrote it): without it dispatch explores every route of the plan, a secondary page's too, "
            "instead of spot-checking it (ADR 0021)."
        )
    # found by review: route scoping (ADR 0007) covers `approvals` items only, and an untraced exploration of several
    # pages still wrote its approved changes as lines, so one page's approval hid an unapproved write on the others
    if plan_file.kind(doc) == "explore" and approvals.may_change_lines(doc):
        plain.append(
            "`may_change` names no page, so each line reaches every page's brief of this exploration and a change "
            "approved for one page hides an unapproved write on another: write each as an approved `approvals` item "
            f"naming its `routes` ({approvals.DOC})."
        )
    said += [plan_file.LintItem(w, "quality", stop=False) for w in plain]
    said += approval_warnings(doc, run_dir)
    said += precheck.case_lint_warnings(doc)
    impact = impact_map.read(doc, None, run_dir)
    said += impact.lint
    said += plan_shape_warnings(doc)
    if is_gated(doc):
        said += uncovered_said(doc, cases, run_dir)
        said += unassumed_question_refusals(doc)
    said += [plan_file.LintItem(w, "ac fidelity") for w in ac_fidelity_warnings(doc)]
    said += unknown_acs(plan_file.tickets(doc), cases)
    said += plain_words_warnings(doc, impact)
    return said + quality_warnings(doc, run_dir)


_CREATE_STEP_RE = re.compile(r"(?<!\bno\s)(?<!\bnot\s)\b(?:create|add|new)\b", re.I)

_PRECOND_STOP = frozenset(
    "the and for with that this from have must has are not before after when into onto over need needs only "
    "role roles flag flags feature features require requires required enable enabled disable disabled "
    "user users account accounts permission permissions capability capabilities license licensed "
    "setting settings config configured active available exist exists existing present state target environment".split()
)


def _texts_of(raw: object) -> list[str]:
    items = [raw] if isinstance(raw, (str, dict)) else raw if isinstance(raw, list) else []
    out: list[str] = []
    for item in items:
        text = workspace.flat(item.get("text")) if isinstance(item, dict) else workspace.flat(item)
        if text and text not in out:
            out.append(text)
    return out


INSTRUCTION_RE = re.compile(  # a precondition worded as what to do or not do, not as a state the app is in
    r"\s*(?:cancel|close|leave|exit|set(?!\s+up\b)|select|choose|pick|click|press|open|fill|enter|type(?=[^.;]*\b(?:in|into)\b)|wait|avoid|never"
    r"|do\s+not|don'?t)\b(?![^.;]*\b(?:must|has|have)\b)"  # `Open alarms must be cleared` is a state
    r"|[^.;]*\bmust\s+(?:not\s+)?be\s+(?:cancell?ed|closed|selected|chosen|picked|clicked|pressed|filled|entered|typed)\b",
    re.I,
)


def _singular(word: str) -> str:
    return word[:-1] if len(word) > 4 and word.endswith("s") else word


def _precond_addressed(precond: str, corpus_words: set[str]) -> bool:
    """Whether test data, a live check or an approval speaks of `precond`: a third of its words (two at least, a
    plural as its singular), so two everyday nouns of a long one (`device`, `program`) do not pass for it."""
    if not corpus_words:
        return False
    words = {_singular(w) for w in re.findall(r"[a-z0-9]+", precond.lower()) if len(w) >= 4 and w not in _PRECOND_STOP}
    if not words:
        return False
    hits = len(words & {_singular(w) for w in corpus_words})
    return hits >= min(len(words), max(2, -(-len(words) // 3)))


def _component_checks(
    plan: JsonObj,
    cases: list[JsonObj],
    test_data: dict[str, str],
    items: list[approvals.ApprovalItem],
    filtered: bool,
) -> list[JsonObj]:
    """Component preconditions and compatibility gates from `source_analysis.components[]` (and top-level
    `source_analysis.compatibility`), warning-only for Stage 3 (`qa-mem plan-lint`, never a dispatch refusal)."""
    sa = plan.get("source_analysis")
    if not isinstance(sa, dict):
        return []
    case_routes = [r for c in cases if (r := workspace.flat(c.get("route")))]
    checked = [  # a live check names a precondition precheck verifies before the run
        workspace.flat(lc.get(k))
        for c in cases
        if isinstance(c.get("live_checks"), list)
        for lc in c["live_checks"]
        if isinstance(lc, dict)
        for k in ("check", "expect")
    ]
    corpus_parts = [
        *test_data.values(),
        *checked,
        *(i.summary for i in items),
        *(i.target for i in items),
        *(str(v) for i in items for v in i.parameters.values()),
    ]
    corpus_words = set(re.findall(r"[a-z0-9]+", " ".join(corpus_parts).lower()))

    checks: list[JsonObj] = []
    comps = sa.get("components")
    if isinstance(comps, list):
        for comp in comps:
            if not isinstance(comp, dict):
                continue
            preconds = _texts_of(comp.get("preconditions"))
            compat = _texts_of(comp.get("compatibility"))
            if not preconds and not compat:
                continue
            route = workspace.flat(comp.get("route"))
            if (
                filtered
                and route
                and route != "*"
                and case_routes
                and not any(core.same_page(route, cr) for cr in case_routes)
            ):
                continue
            unaddr = [  # an instruction (cancel, never press Enter) is conduct the explorer follows, not state to check
                p for p in preconds if not INSTRUCTION_RE.match(p) and not _precond_addressed(p, corpus_words)
            ]
            checks.append(
                {
                    "component": workspace.flat(comp.get("component")) or "Component",
                    "route": route,
                    "preconditions": preconds,
                    "compatibility": compat,
                    "unaddressed_preconditions": unaddr,
                }
            )
    top_compat = _texts_of(sa.get("compatibility"))
    if top_compat:
        seen_compat = {g.lower() for c in checks for g in c["compatibility"]}
        extra = [g for g in top_compat if g.lower() not in seen_compat]
        if extra:
            checks.append(
                {
                    "component": "Feature",
                    "route": "",
                    "preconditions": [],
                    "compatibility": extra,
                    "unaddressed_preconditions": [],
                }
            )
    return checks


def audit_summary(plan: JsonObj, run_dir: str | Path, case_ids: Iterable[str] | None = None) -> JsonObj:
    """`qa-mem plan-lint`'s read of a plan before its run approvals are asked (references/run-setup.md, Run
    approvals): its tickets' test data, its needed approvals with what each target and parameter lacks, component
    preconditions and compatibility gates, what the dispatch gate refuses, the approval and rule warnings, and the
    plan lint's other warnings. `case_ids`: only those cases, their tickets and the items naming one of them or none
    (the gate's refusals as dispatch of them would make them, approval_warnings' _in_scope); the other warnings are the
    whole plan's. The plan's items are read once (read): each list is its items of a field."""
    ids = None if case_ids is None else list(case_ids)
    want = None if ids is None else set(ids)
    a = approvals.read(plan)
    tickets = plan_file.tickets(plan)
    cases = [c for c in plan_file.entries(plan, "cases") if want is None or workspace.flat(c.get("id")) in want]
    keys = {_ticket_of(c) for c in cases}
    mine = [t for t in tickets if want is None or plan_file.key(t) in keys or ("" in keys and len(tickets) == 1)]
    rules_text = workspace.read_rules(core.project_of(run_dir))
    rules = safety_rules.parse(rules_text)
    refused = refusals(plan, run_dir, ids)  # what the gate refuses of a dispatch of `ids`, and nothing it does not
    live_checks = precheck.audit_data(plan, run_dir, ids)
    items = read(plan, run_dir)
    test_data = {t["key"]: said for t in mine if (said := "; ".join(_test_data_of(t)))}
    scoped_items = [i for i in a.items if want is None or not i.cases or want & set(i.cases)]
    sa = plan.get("source_analysis")
    trace_status = None
    if isinstance(sa, dict) and str(sa.get("summary") or "").strip():
        from . import ingest

        trace_status = ingest.plan_trace_status(run_folder.plan(run_dir))
    return {
        "kind": plan_file.kind(plan),
        "run_dir": str(run_dir),
        "rules_loaded": bool(rules_text),
        "rules_read": rules.read,
        "case_count": len(cases),
        "test_data": test_data,
        "run_approvals": {
            "present": a.present,
            "reviewed": a.reviewed,
            "items": [
                {
                    "id": i.id,
                    "kind": i.kind,
                    "status": i.status,
                    "target": i.target,
                    "cases": i.cases,
                    "routes": i.routes,
                    "parameters": i.parameters,
                    "missing_target": approvals.is_placeholder(i.target),
                    "vague_target": approvals.is_vague_target(i.target),
                    "missing_params": i.missing_params,
                    "auto_dropped": approvals.is_read_only_target_scope(i, plan, rules),
                }
                for i in scoped_items
            ],
        },
        "component_checks": _component_checks(plan, cases, test_data, scoped_items, want is not None),
        "live_checks": live_checks,
        "trace_status": trace_status,
        "gate_refusals": [i.text for i in refused],
        "ac_fidelity": [i.text for i in items if i.source == "ac fidelity"],
        "approval_warnings": [
            i.text
            for i in items
            if i.source in APPROVAL_LINT and not i.refuses and (want is None or _in_scope(i, want))
        ],
        "other_warnings": [  # what the plan hook says beside those, but a refusal it words as one (`refused`)
            sentence(i) for i in items if i.source not in (*APPROVAL_LINT, "ac fidelity") and not i.refused
        ],
    }


def format_audit(summary: JsonObj) -> str:
    """audit_summary as `qa-mem plan-lint` prints it: what the run's approval review shows the user, then what to fix
    or ask first."""
    n, ok = summary["case_count"], summary["rules_loaded"]
    out = [f"PLAN LINT ({summary['run_dir']}: {summary['kind']}, {n} case{'s' * (n != 1)}, qa-rules.md "
           f"{'read' if ok else 'none'})"]  # fmt: skip
    data = summary["test_data"]
    out += ["", "TEST DATA:", *([f"- {k}: {v}" for k, v in data.items()] or ["- none"])]
    block = summary["run_approvals"]
    reviewed = (
        "missing" if not block["present"] else {True: "true", False: "false"}.get(block["reviewed"], "unreadable")
    )
    live_checks = summary.get("live_checks") or []
    by_case_lc: dict[str, list[JsonObj]] = {}
    for lc in live_checks:
        by_case_lc.setdefault(lc["case_id"], []).append(lc)
    out += ["", f"APPROVALS (reviewed: {reviewed}):"]
    for i in block["items"]:
        if i.get("auto_dropped"):
            out.append(
                f"- {i['id']} {i['kind'] or '?'} [auto-dropped: read-only, no approval needed]: target "
                f"{i['target'] or '(none)'}; cases {', '.join(i['cases']) or '(none)'}"
            )
            continue
        lacks = ["placeholder target"] * i["missing_target"] + ["vague target"] * i["vague_target"]
        lacks += [f"no value for {', '.join(i['missing_params'])}"] if i["missing_params"] else []
        params = "; ".join(f"{k}: {v or '(blank)'}" for k, v in i["parameters"].items())
        linked = [lc for cid in i["cases"] for lc in by_case_lc.get(cid, ())]
        if linked:
            bad_lc = [lc for lc in linked if lc["state"] != "pass"]
            if not bad_lc:
                pc = f"precheck: {len(linked)}/{len(linked)} pass"
            else:
                pc = "precheck: " + ", ".join(
                    f"{lc['case_id']}#{lc['index']} {lc['state'].upper()}"
                    + (f" ({core.short(lc['observed'] or lc['reason'], 40)})" if lc["state"] != "missing" else "")
                    for lc in bad_lc
                )
        else:
            pc = ""
        out.append(
            f"- {i['id']} {i['kind'] or '?'} {i['status'] or '?'}: target {i['target'] or '(none)'}; cases "
            f"{', '.join(i['cases']) or '(none)'}"
            + (f"; routes {', '.join(i['routes'])}" if i["routes"] else "")
            + (f"; {params}" if params else "")
            + (f"; {pc}" if pc else "")
            + (f" [{'; '.join(lacks)}]" if lacks else "")
        )
    if not block["items"]:
        out.append("- none")
    if live_checks:
        out += ["", "LIVE CHECKS / PRECHECK:"]
        for lc in live_checks:
            tenant = f" [tenant: {lc['tenant']}]" if lc.get("tenant") else ""
            tag = lc["state"].upper()
            if lc.get("accepted_blocked"):
                tag += " (accepted BLOCKED)"
            detail = lc["observed"] or lc["reason"]
            when = f" at {lc['checked_at']}" if lc.get("checked_at") else ""
            out.append(
                f"- {lc['case_id']}#{lc['index']} ({lc['route']}{tenant}): {lc['check']} [expect: {lc['expect']}] "
                f"-> {tag}: {detail}{when}"
            )
    checks = summary.get("component_checks") or []
    if checks:
        out += ["", "COMPONENT PRECONDITIONS & COMPATIBILITY:"]
        for c in checks:
            where = f" ({c['route']})" if c.get("route") else ""
            out.append(f"- {c['component']}{where}:")
            unaddr = set(c.get("unaddressed_preconditions") or ())
            for p in c.get("preconditions") or ():
                mark = " [not in test_data, live_checks or approvals]" if p in unaddr else ""
                out.append(f"  precondition: {p}{mark}")
            for g in c.get("compatibility") or ():
                out.append(f"  compatibility: {g}")
    ts = summary.get("trace_status")
    if isinstance(ts, dict) and ts.get("detail"):
        out += ["", f"TRACE MEMORY: {ts['detail']}"]
    if read := summary.get("rules_read"):  # the lint's reading, for the reader to check a rule warning against
        out += ["", "RULES READ (qa-rules.md, by line; a line not listed turns no check on):"]
        out += [f"- {n}: {'; '.join(marks)}" for n, marks in read.items()]
    parts = (
        ("DISPATCH GATE REFUSALS:", summary["gate_refusals"]),
        ("AC FIDELITY WARNINGS:", summary.get("ac_fidelity") or []),
        ("APPROVAL & RULE WARNINGS:", summary["approval_warnings"]),
        ("OTHER LINT WARNINGS:", summary["other_warnings"]),
    )
    has_unaddressed = any(c.get("unaddressed_preconditions") for c in checks)
    trace_pending = isinstance(ts, dict) and ts.get("state") in ("pending", "held", "skipped")
    if not any(said for _, said in parts):
        if has_unaddressed:
            return "\n".join(
                [
                    *out,
                    "",
                    "plan-lint: unaddressed component preconditions above — add a read-only `live_checks` entry for "
                    "each on a case on its route so precheck verifies it before the run, or name it in test_data or "
                    "an approval (warning only)",
                ]
            )
        if trace_pending:
            return "\n".join([*out, "", "plan-lint: clean (trace memory note above is warning only)"])
        return "\n".join([*out, "", "plan-lint: clean (no refusals or warnings)"])
    for head, said in parts:
        out += ["", head, *[f"- {w}" for w in said]] if said else []
    return "\n".join(out)


def _shown_at() -> dict[str, str]:
    """{module route: the shell route it is shown at} from the code map, read-only: one page's two spellings are one
    brief (dispatch's aliases); {} without a memory DB."""
    import sqlite3

    from . import codemap

    try:
        con = core.connect_ro()
    except (OSError, sqlite3.Error):
        return {}
    if con is None:
        return {}
    try:
        out: dict[str, str] = {}
        for shell, (_, module) in sorted(codemap.module_bindings(con).items()):
            if module:
                out.setdefault(module, shell)
        return out
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def _may_change_cut(plan: JsonObj) -> list[str]:
    """What of plan.json's `may_change` no brief passes on to the explorer, as warnings. Found by audit: lines past the
    limit never reached the brief's MAY CHANGE block, and the cases that needed them ended BLOCKED with no word why."""
    n, chars = approvals.MAY_CHANGE_LINES, workspace.LINE_CHARS
    many = len(approvals.may_change_lines(plan)) + len(approvals.read(plan).items) > n  # else no page can be cut
    extra, long = approvals.may_change_cut(plan, _shown_at() if many else None)
    out = []
    if extra:
        out.append(
            f"`may_change` has {n + extra} lines for one page: a brief passes on only the first {n}; the other {extra} are not passed "
            "to the explorer, so a case that needs one ends BLOCKED. Merge or drop lines."
        )
    if long:
        what, rest, it = (
            ("1 `may_change` line is", "the rest of it is", "it")
            if long == 1
            else (f"{long} `may_change` lines are", "the rest of each is", "them")
        )
        out.append(
            f"{what} over {chars} characters: a brief passes on only the first {chars}; {rest} not passed to the "
            f"explorer. Shorten {it}."
        )
    return out


def _ticket_of(case: JsonObj) -> str:
    """A case's ticket key spelled as plan_file.key spells a ticket's (found by audit: `proj-1 ` covered nothing)."""
    return str(case.get("ticket") or "").strip().upper()


def uncovered_said(plan: JsonObj, cases: list[JsonObj], run_dir: str | Path | None = None) -> list[LintItem]:
    """Each AC no case of its ticket covers (and not validly `excluded`), a refusal in the dispatch gate's words; the
    plan lint says them when plan.json is written, with what dispatch refuses until (`refused`)."""
    said = lambda a: core.short(plan_file.text(a.get("text")), 80) or "?"
    rules = workspace.read_rules(core.project_of(run_dir)) if run_dir else ""
    open_qs = plan_file.open_question_nums(plan)
    refusal = lambda text, until: plan_file.LintItem(text, "ac", refuses=True, refused=f"the plan until {until}")
    out: list[LintItem] = []
    for t in plan_file.tickets(plan):
        mine = [c for c in cases if _ticket_of(c) == plan_file.key(t)]
        covered = {a for c in mine for a in results.case_acs(c)}
        for a in plan_file.entries(t, "acs"):
            aid = results.ac_id(a)
            if not aid or results.ac_key(aid) in covered:
                continue
            ex = plan_file.ac_exclusion(a)
            if not ex.present:
                out.append(refusal(f"{t['key']} {aid} ({said(a)}) has no case", "it has one"))
            elif err := plan_file.exclusion_error(ex, rules, open_qs):
                out.append(refusal(f"{t['key']} {aid} ({said(a)}) has invalid `excluded`: {err}", "fixed"))
    return out


_AC_STOP = frozenset(
    "a an the to of in is are be been being was were for and or nor but that with on as by at from this "
    "these those it its they them their should must will can may shall would could when if then than into "
    "onto upon per any all each both such also have has had do does did".split()
)
_AC_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_'-]*")
_AC_MIN_WORDS = 5
_AC_DROP_THRESHOLD = 0.20


def _dropped_phrases(source_text: str, plan_text: str) -> tuple[float, int, int, list[str]]:
    """Compare content words of `source_text` (ticket AC) vs `plan_text` (plan AC). Returns (ratio, dropped_count,
    total_content_words, dropped_phrases); phrases is [] when total < _AC_MIN_WORDS or ratio <= _AC_DROP_THRESHOLD."""
    src_tokens = [(m.group(0), m.group(0).lower()) for m in _AC_WORD_RE.finditer(source_text)]
    content = [i for i, (_, low) in enumerate(src_tokens) if low not in _AC_STOP and len(low) >= 2]
    if len(content) < _AC_MIN_WORDS:
        return 0.0, 0, len(content), []
    plan_words = {m.group(0).lower() for m in _AC_WORD_RE.finditer(plan_text)}
    plan_stems = plan_words | {w.rstrip("s") for w in plan_words if len(w) > 3}
    kept = lambda low: low in plan_words or (len(low) > 3 and low.rstrip("s") in plan_stems)
    dropped = [i for i in content if not kept(src_tokens[i][1])]
    ratio = len(dropped) / len(content)
    if ratio <= _AC_DROP_THRESHOLD:
        return ratio, len(dropped), len(content), []
    kept_content = set(content) - set(dropped)
    runs: list[tuple[int, int]] = []
    for idx in dropped:
        if runs and not any(k in kept_content for k in range(runs[-1][1] + 1, idx)):
            runs[-1] = (runs[-1][0], idx)
        else:
            runs.append((idx, idx))
    phrases = [core.short(" ".join(src_tokens[i][0] for i in range(a, b + 1)), 60) for a, b in runs]
    return ratio, len(dropped), len(content), phrases


def ac_fidelity_by_ticket(
    plan: JsonObj, live_sources: dict[str, tuple[list[str], dict[str, str]]] | None = None
) -> dict[str, list[str]]:
    """Per-ticket AC fidelity warnings: missing ticket AC ids (`source_ac_ids`; excluded counts as present) and plan
    ACs that trim >20% of the ticket AC's content words, listing the dropped phrases. `live_sources` ({KEY: (ids,
    texts)}) lets prep compare existing folders against live Jira even before `source_ac_ids` was stored."""
    live = live_sources or {}
    by_ticket: dict[str, list[str]] = {}
    for t in plan_file.tickets(plan):
        k = plan_file.key(t)
        src_ids, src_texts = live.get(k) or (plan_file.source_ac_ids(t), plan_file.source_acs(t))
        if not src_ids and not src_texts:
            continue
        plan_by_id = {results.ac_key(aid): a for a in plan_file.entries(t, "acs") if (aid := results.ac_id(a))}
        warns: list[str] = []
        if missing := [aid for aid in src_ids if results.ac_key(aid) not in plan_by_id]:
            warns.append(
                f"{t['key']} omits ticket AC{'s' * (len(missing) != 1)} {', '.join(missing)} from `acs`: keep every "
                "numbered ticket AC (add cases, or mark `excluded` only for a user decision or hard ban)"
            )
        for aid, src_text in src_texts.items():
            a = plan_by_id.get(results.ac_key(aid))
            if a is None:
                continue
            ratio, dropped_n, total_n, phrases = _dropped_phrases(src_text, plan_file.text(a.get("text")))
            if phrases:
                shown = ", ".join(f'"{p}"' for p in phrases[:5]) + (
                    f" (+{len(phrases) - 5} more)" if len(phrases) > 5 else ""
                )
                warns.append(
                    f"{t['key']} {aid} trims {round(ratio * 100)}% of the ticket AC's words "
                    f"({dropped_n}/{total_n} dropped: {shown}): keep the ticket AC text verbatim (references/jira.md)"
                )
        if warns:
            by_ticket[t["key"]] = warns
    return by_ticket


def ac_fidelity_warnings(
    plan: JsonObj, live_sources: dict[str, tuple[list[str], dict[str, str]]] | None = None
) -> list[str]:
    """Flattened AC fidelity warnings across all tickets of `plan` (ac_fidelity_by_ticket)."""
    return [w for ws in ac_fidelity_by_ticket(plan, live_sources).values() for w in ws]


def _kind_said(plan: JsonObj) -> list[str]:
    """How the plan's `kind` is read when it is none of plan_file.KINDS: what the plan holds, or explore for an older
    version's."""
    said, kind = plan.get("kind"), plan_file.kind(plan)
    if isinstance(said, str) and said in plan_file.KINDS:
        return []
    if kind == "explore":
        return [f"`kind` {said!r} is an older version's: read as `explore`"]
    holds = f"read as `{kind}` (it has {'cases' if kind == 'plan' else 'no cases'})"
    if "kind" not in plan or said is None:
        return [f"`kind` is missing: {holds}"]
    return [f"`kind` {said!r} is none of {', '.join(plan_file.KINDS)}: {holds}"]


def plan_shape_warnings(plan: JsonObj) -> list[LintItem]:
    """The plan lint's warnings for what every check reads past: a `kind` none of plan_file.KINDS (how it is read),
    `tickets` or `cases` that is no list, a ticket with no text key (it gets no verdict), `acs` that is no list, an AC
    with no id or one its ticket repeats (none is checked as an AC), a multi-ticket plan's case naming no ticket, and
    a case whose `ticket` names a key the plan lacks (results.merged_cases: it is no ticket's; a warning, never a
    refusal: ticket_verdict keeps every ticket from PASSED while it does not pass)."""
    out = _kind_said(plan)
    out += [f"`{k}` must be a list of objects (references/planning.md)" for k in ("tickets", "cases")
            if k in plan and not isinstance(plan[k], list)]  # fmt: skip
    tickets = plan.get("tickets")
    seen_keys: dict[str, str] = {}
    for n, t in enumerate(tickets if isinstance(tickets, list) else [], 1):
        key = t.get("key") if isinstance(t, dict) else None
        name = key if isinstance(key, str) and key.strip() else f"ticket {n}"
        if name != key:
            out.append(f"{name} needs a text `key`: without one it gets no verdict and its ACs are not checked")
        else:
            canon = str(key).strip().upper()
            if canon in seen_keys:
                out.append(
                    f"`tickets` repeats {key} (already listed as {seen_keys[canon]}): merge into one ticket entry"
                )
            else:
                seen_keys[canon] = str(key)
        acs = t.get("acs") if isinstance(t, dict) else None
        if acs is not None and not isinstance(acs, list):
            out.append(f"{name}: `acs` must be a list of objects, each with its `id`: none is checked as it is")
            continue
        seen: set[str] = set()
        for m, a in enumerate(acs or [], 1):
            aid = results.ac_id(a) if isinstance(a, dict) else ""
            if not aid:
                out.append(f"{name}: AC {m} needs an `id` (AC-<n>): an AC without one is not checked")
            elif results.ac_key(aid) in seen:
                out.append(f"{name} repeats AC id {aid}")
            seen.add(results.ac_key(aid))
    items = _of("", "quality", out)
    for c in plan_file.entries(plan, "cases") if seen_keys else []:
        cid, named = workspace.flat(c.get("id")), results.ticket_keys(c.get("ticket"))
        if unknown := [k for k in named if k not in seen_keys]:  # merged_cases' rule: the case is no ticket's
            said = (
                f"{cid or 'a case'}'s `ticket` names {', '.join(unknown)}, which is no ticket of this plan: name only "
                "the plan's ticket keys (several separated by commas); until then its result counts for no ticket, "
                "and while it does not pass no ticket can pass"
            )
            items += _of(cid, "quality", [said])
        elif not named and len(seen_keys) > 1:
            said = f"{cid or 'a case'} has no `ticket`: in a multi-ticket plan, name the ticket key it belongs to"
            items += _of(cid, "quality", [said])
    return items


def unknown_acs(tickets: Iterable[JsonObj], cases: Iterable[JsonObj]) -> list[LintItem]:
    """A warning for each AC a case (merged_cases', its ticket resolved) names that its ticket doesn't list: that
    case covers nothing. A ticket listing no AC is not checked."""
    out: list[LintItem] = []
    cases = list(cases)
    for t in tickets:
        have = {results.ac_key(results.ac_id(a)) for a in results.entries(t, "acs") if results.ac_id(a)}
        for c in (c for c in cases if have and _ticket_of(c) == plan_file.key(t)):
            seen_bad: set[str] = set()
            for raw, k in sorted(results.case_ac_tokens(c), key=lambda p: p[1]):
                if k not in have and k not in seen_bad:
                    seen_bad.add(k)
                    said = f"{c['id']} names {raw}, which {t['key']} doesn't have: fix the case's `ac` in plan.json"
                    out.append(_one(c["id"], "ac", said))
    return out


def _coded(text: str, rev: list[str]) -> list[str]:
    """Code names (md.code_names) plus any source_analysis.revision commit hash present in user-facing text."""
    return list(dict.fromkeys(md.code_names(text) + [h for h in rev if h in text]))


def plain_words_warnings(plan: JsonObj, impact: impact_map.ImpactMap) -> list[LintItem]:
    """The plan lint's words check, warnings only: the fields a report shows people (each ticket's `overview`, each
    affected location's `area`, `component` and `expected`, each ruled-out route's `reason`, the discovery gaps a
    key of impact_map.GAP_SOURCES names: `inaccessible_areas`, `uncertain_areas`) holding a code name (md.code_names)
    or a `source_analysis.revision` commit hash, and a ticket of an analysis, plan or ticket run with no overview;
    `impact` is the plan's impact map (impact_map.read). The technical fields (`relationship`, `files`, the rest of
    `source_analysis`) are the plan's own record, never read here. Kept out of the impact map's warnings, which the
    report's validation repeats into the handoff: the plan hook says these once, as the plan is written."""
    if not isinstance(plan, dict):
        return []
    rule = "write it in the app's own words (references/feature-trace.md, Plain-English output rules)"
    rev = md.revision_hashes(plan.get("source_analysis"))
    out: list[str] = []
    for t in plan_file.tickets(plan):
        overview = plan_file.text(t.get("overview"))
        if not overview and plan_file.kind(plan) in ("analysis", "plan", "ticket"):
            out.append(
                f"{t['key']} has no overview: write 2-4 plain sentences on what the ticket changes, why, and what a "
                "user sees after it (references/planning.md)"
            )
        if names := _coded(overview, rev):
            out.append(f"{t['key']} overview names code ({', '.join(names)}): {rule}")
        if rev and (fixed := plan_file.text(t.get("fixed_note"))) and (hits := [h for h in rev if h in fixed]):
            out.append(f"{t['key']} fixed_note names code ({', '.join(hits)}): {rule}")
    for x in impact.locations:
        for field in ("area", "component", "expected"):
            if names := _coded(plan_file.text(x.entry.get(field)), rev):
                out.append(f"{x.id} {field} names code ({', '.join(names)}): {rule}")
    for r in impact.ruled_out:
        if names := _coded(r["reason"], rev):
            out.append(f"ruled-out {r['route']} reason names code ({', '.join(names)}): {rule}")
    for path in impact_map.GAP_SOURCES:  # the keyed discovery gaps, read as the report reads them; memory corrections
        if callable(path):  # have their own check (quality_warnings)
            continue
        label = path[-1].replace("_areas", "").replace("_", " ")
        for n, said in enumerate(impact_map.gap_texts(plan, path), 1):
            if names := _coded(said, rev):
                out.append(f"{label} area {n} names code ({', '.join(names)}): {rule}")
    items = _of("", "quality", out)
    if rev:
        for c in plan_file.entries(plan, "cases"):
            cid = core.as_text(c.get("id")) or "a case"
            for field in ("title", "expected"):
                if hits := [h for h in rev if h in plan_file.text(c.get(field))]:
                    items.append(_one(c.get("id"), "quality", f"{cid} {field} names code ({', '.join(hits)}): {rule}"))
    return items


EVIDENCE = ("Intended", "Source-verified", "Runtime-verified")  # an impact_map entry's labels (feature-trace.md)
CASE_FIELDS = ("steps", "expected", "priority", "route")  # what an explorer needs of a gated plan's case


def _filled(v: object) -> bool:
    return bool([x for x in v if core.as_text(x).strip()]) if isinstance(v, list) else bool(core.as_text(v).strip())


def _norm(v: object) -> str:
    items = v if isinstance(v, list) else [v]
    return " | ".join(" ".join(core.as_text(x).lower().split()) for x in items)


def _ids(v: object) -> list[str]:
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []


def quality_warnings(plan: JsonObj, run_dir: str | Path) -> list[LintItem]:
    """The plan lint's quality part, warnings only (the gate never reads them, ADR 0013), each silent on a plan that
    doesn't use what it checks: a gated plan's case with no steps, expected, priority, route or navigation; a case with no title; a case tied to no AC, impact entry or risk with no rationale; structured risks (a High one no
    case covers, risks and cases that disagree); an impact_map evidence label that is none; code names in a memory
    correction; a page named by its module route where the saved walk gives its shell route; the saved walk of another
    ticket or of an older HEAD; two cases alike; an open question or assumption over QUESTION_WORDS words; a Defect fix with no defect_analysis or no original repro case."""
    cases = [c for c in raw if isinstance(c, dict)] if isinstance(raw := plan.get("cases"), list) else []
    tickets = plan_file.tickets(plan)
    return (
        _case_warnings(plan, cases, tickets)
        + _ac_exclusion_warnings(plan, cases, tickets, run_dir)
        + unsourced_expected_warnings(plan, cases, tickets)
        + _risk_warnings(plan, cases, tickets)
        + _trace_warnings(plan, run_dir, tickets)
        + _duplicates(cases)
        + _of("", "quality", _long_questions(plan))
        + _of("", "quality", [
            f"{t['key']} is a {t.get('issue_type')}: add `defect_analysis` (root_cause, trigger_conditions, "
            "sibling_paths) and cases for its exact repro, its trigger variations and its sibling paths "
            "(references/planning.md, Defect fix)"
            for t in tickets
            if plan_file.defect_fix(t) and not t.get("defect_analysis")
        ])
        + _of("", "quality", [
            f"{t['key']} is a {t.get('issue_type')}: mark the case that repeats its reported steps "
            f'`"category": "{plan_file.ORIGINAL_REPRO}"`: its Jira comment says whether the defect still reproduces '
            "(references/planning.md, Defect fix)"
            for t in tickets
            if plan_file.defect_fix(t)
            and cases
            and not any(plan_file.original_repro(c) and _owned(c, t, tickets) for c in cases)
        ])
    )  # fmt: skip


_QID_RE = re.compile(r"\bQ(\d+)\b", re.I)
QUESTION_WORDS = 30  # a question or its assumption longer than this reads as background: REPORT.md shows it whole


def _long_questions(plan: JsonObj) -> list[str]:
    """An open question, or its assumption, over QUESTION_WORDS words (found in real use: REPORT.md's questions read as
    paragraphs of the trace behind them)."""
    out = []
    for q in results.question_items(plan, "plan"):
        if q["resolved"]:
            continue
        qid = f"Q{n}" if (n := results.own_number(q["text"])) else "A question"
        for part, text in (("", results.question_said(q)), ("'s assumption", plan_file.text(q.get("assumption")))):
            if (words := len(text.split())) > QUESTION_WORDS:
                out.append(
                    f"{qid}{part} is {words} words: ask one short question a person answers in a few words, its "
                    "background in the case or source_analysis (references/planning.md, A question)"
                )
    return out


_EXAMPLE_PHRASE_RE = re.compile(
    r"(?:for\s+example|e\.g\.|such\s+as)\s+[^.;)\n]+|'Example:[^']*'|\"Example:[^\"]*\"",
    re.I,
)
_CLOCK_TIME_RE = re.compile(r"\b\d{1,2}:\d{2}(?:\s*(?:to|[-–—])\s*\d{1,2}:\d{2})?\b", re.I)
_ENTITY_NUM_RE = re.compile(
    r"\b(?:plan|pattern|program|corridor|detector|row|item|step|tab|page|column|signal|intersection|zone|device"
    r"|group|schedule|option)\s+\d+\b",
    re.I,
)
_RANGE_VAL_RE = re.compile(r"(?<![:\w.-])\b\d+(?:\.\d+)?\s*(?:to|[-–—]|through|\.\.)\s*\d+(?:\.\d+)?\b(?![:\w.])", re.I)
_LIMIT_NUM_RE = re.compile(
    r"(?:(?:max(?:imum)?|min(?:imum)?|at\s+least|at\s+most|up\s+to|over|under|above|below|exceed(?:s|ing)?|"
    r"limit(?:\s+of)?|cap(?:ped\s+at)?|<=?|>=?|±)\s*(\d+(?:\.\d+)?)"
    r"|(?<![A-Za-z0-9_.-])(\d+(?:\.\d+)?)\s*(?:%|px|em|rem|ms|sec(?:ond)?s?|min(?:ute)?s?|h(?:our)?s?|days?|"
    r"weeks?|months?|kb|mb|gb|chars?|characters?|bytes?|digits?|words?|decimals?|km/h|mph)\b"
    r"|(?<![A-Za-z0-9_.-])(\d+(?:\.\d+)?)\s+(?:is\s+)?(?:rejected|refused|blocked|disallowed|invalid|accepted|"
    r"allowed|clamped|truncated|capped)\b"
    r"|\b(?:reject(?:s|ed)?|refus(?:e[sd]?|ing)|block(?:s|ed)?|accept(?:s|ed)?|allow(?:s|ed)?|clamp(?:s|ed)?)\s+"
    r"(?:values?\s+)?(\d+(?:\.\d+)?)\b)",
    re.I,
)
_NUM_VAL_RE = re.compile(r"(?<![A-Za-z0-9_.:-])\d+(?:\.\d+)?(?![A-Za-z0-9_.:-])")
_FORMAT_VAL_RE = re.compile(
    r"\b(?:YYYY[-/]MM[-/]DD|MM[-/]DD[-/]YYYY|DD[-/]MM[-/]YYYY|HH:MM(?::SS)?|ISO[- ]?8601|RFC[- ]?3339)\b"
)
_QUOTED_ERR_RE = re.compile(
    r"\b(?:error|validation|warning|alert|toast|banner|reject\w*|refus\w*|invalid|limit)\b[^.;\n]{0,20}"
    r"(?<!\w)(?:'([^'\n]{4,100})'|\"([^\"\n]{4,100})\")(?!\w)",
    re.I,
)
_ID_PREFIX_RE = re.compile(r"\b(?:TC|AC|IMP|BUG|PROJ|QA|R|Q|V|I)-?\d+\b", re.I)
_BARE_INT_RE = re.compile(r"\b\d+\b")


def unassumed_question_refusals(plan: JsonObj, given_ids: Iterable[str] | None = None) -> list[LintItem]:
    """Refuse a case whose `expected` cites an open plan question (`See Q<n>`) with no `assumption` (ADR 0013):
    running it would burn an explorer pass and end QUESTION with no oracle."""
    open_no_assump: set[str] = set()
    for q in results.question_items(plan, "plan"):
        if q["resolved"] or workspace.flat(q.get("assumption")):
            continue
        if n := results.own_number(q["text"]):
            open_no_assump.add(f"Q{n}")
    if not open_no_assump:
        return []
    want = None if given_ids is None else {workspace.flat(x) for x in given_ids}
    out: list[LintItem] = []
    for c in plan_file.entries(plan, "cases"):
        cid = workspace.flat(c.get("id"))
        if not cid or (want is not None and cid not in want):
            continue
        exp = plan_file.text(c.get("expected"))
        cited = list(dict.fromkeys(f"Q{m.group(1)}" for m in _QID_RE.finditer(exp)))
        for qid in cited:
            if qid in open_no_assump:
                said = (
                    f"{cid}'s `expected` cites open {qid} which has no `assumption`: add an `assumption` on {qid} "
                    f"(oracle for this run) or resolve {qid} before dispatch"
                )
                out.append(plan_file.LintItem(said, "question", refuses=True, cases=(cid,)))
    return out


def _ticket_oracle_corpus(plan: JsonObj, case: JsonObj, tickets: list[JsonObj]) -> str:
    """Authoritative text for `case`: its ticket's summary, overview, ACs, source ACs, resolved questions, and
    assumptions of open questions cited by `case`."""
    parts: list[str] = []
    key = _ticket_of(case)
    own = [t for t in tickets if plan_file.key(t) == key] if key else tickets if len(tickets) == 1 else []
    for t in own:
        parts += [plan_file.text(t.get("summary")), plan_file.text(t.get("overview"))]
        parts += [plan_file.text(a.get("text")) for a in plan_file.entries(t, "acs")]
        parts += list(plan_file.source_acs(t).values())
    if len(tickets) == 1 and (obj := plan_file.text(plan.get("objective"))):
        parts.append(obj)
    case_qids = {
        f"Q{m.group(1)}"
        for f in ("title", "expected", "steps", "prerequisites", "notes")
        for m in _QID_RE.finditer(plan_file.text(case.get(f)))
    }
    for q in results.question_items(plan, "plan"):
        if q["resolved"]:
            parts += [q["text"], q.get("answer") or ""]
        elif (n := results.own_number(q["text"])) and f"Q{n}" in case_qids and q.get("assumption"):
            parts.append(q["assumption"])
    return " ".join(p for p in parts if p)


def _unsourced_tokens(expected: str, steps_text: str, corpus: str) -> list[str]:
    """Concrete values, ranges, formats or quoted error messages in `expected` absent from `corpus` (warning-only)."""
    stripped = _EXAMPLE_PHRASE_RE.sub(" ", expected)
    clean_exp = _ENTITY_NUM_RE.sub(" ", _CLOCK_TIME_RE.sub(" ", _ID_PREFIX_RE.sub(" ", stripped)))
    corpus_low = corpus.lower()
    corpus_ints = {int(x) for x in _BARE_INT_RE.findall(_ID_PREFIX_RE.sub(" ", corpus))}
    found: list[str] = []
    covered_spans: list[tuple[int, int]] = []

    def add(tok: str) -> None:
        if tok not in found:
            found.append(tok)

    def num_sourced(num_str: str) -> bool:
        if num_str in corpus:
            return True
        val = float(num_str)
        return val.is_integer() and any(abs(int(val) - ci) <= 1 for ci in corpus_ints)

    for m in _RANGE_VAL_RE.finditer(clean_exp):
        raw = m.group(0)
        nums = re.findall(r"\d+(?:\.\d+)?", raw)
        if not all(num_sourced(n) for n in nums):
            add(raw)
        covered_spans.append(m.span())

    for m in _FORMAT_VAL_RE.finditer(stripped):
        if m.group(0).lower() not in corpus_low:
            add(m.group(0))

    for m in _LIMIT_NUM_RE.finditer(clean_exp):
        if any(a <= m.start() and m.end() <= b for a, b in covered_spans):
            continue
        num_str = next((g for g in m.groups() if g), "")
        if num_str and not num_sourced(num_str):
            add(m.group(0).strip())
        covered_spans.append(m.span())

    for m in _NUM_VAL_RE.finditer(clean_exp):
        if any(a <= m.start() and m.end() <= b for a, b in covered_spans):
            continue
        num_str = m.group(0)
        val = float(num_str)
        # Bare single-digit integers (0..9) without a limit/unit/range/reject cue are usually counts or labels
        if val.is_integer() and 0 <= int(val) <= 9:
            continue
        if not num_sourced(num_str):
            add(num_str)

    steps_low = steps_text.lower()
    for m in _QUOTED_ERR_RE.finditer(stripped):
        qtext = (m.group(1) or m.group(2) or "").strip()
        if not qtext or qtext.lower() in corpus_low or qtext.lower() in steps_low:
            continue
        words = [w.lower() for w in re.findall(r"[A-Za-z0-9]+", re.sub(r"<[^>]+>", " ", qtext)) if len(w) >= 3]
        if len(words) < 2:
            continue
        if not any(w in corpus_low or w in steps_low for w in words):
            add(f"'{core.short(qtext, 40)}'")
    return found


def unsourced_expected_warnings(plan: JsonObj, cases: list[JsonObj], tickets: list[JsonObj]) -> list[LintItem]:
    """Warning-only check (ADR 0013): flag concrete values/limits/formats/messages in `case.expected` not found in
    the ticket or resolved questions (skipping cases with `expected_source`, `(from code)`, or tickets with no text)."""
    out: list[LintItem] = []
    for c in cases:
        cid = workspace.flat(c.get("id")) or "a case"
        exp = plan_file.text(c.get("expected"))
        if not exp or _filled(c.get("expected_source")) or "(from code)" in exp.lower():
            continue
        corpus = _ticket_oracle_corpus(plan, c, tickets)
        if len(corpus.split()) < 6:  # stub/minimal test ticket with no real AC text
            continue
        steps_text = plan_file.text(c.get("steps"))
        if bad := _unsourced_tokens(exp, steps_text, corpus):
            said = (
                f"{cid}'s `expected` states concrete value(s) ({', '.join(bad[:4])}) not found in the ticket or a "
                "resolved question: verify against the ticket, cite `expected_source`, or raise a plan question with "
                "an `assumption` (references/planning.md)"
            )
            out.append(_one(c.get("id"), "quality", said))
    return out


def _ac_exclusion_warnings(
    plan: JsonObj, cases: list[JsonObj], tickets: list[JsonObj], run_dir: str | Path
) -> list[LintItem]:
    """Contradictions where an AC is both covered by a case and marked `excluded`, plus invalid `excluded` on an
    ungated plan (e.g. an analysis; gated plans already report invalid `excluded` in uncovered_said)."""
    out: list[LintItem] = []
    gated = is_gated(plan)
    rules = workspace.read_rules(core.project_of(run_dir)) if run_dir and not gated else ""
    open_qs = plan_file.open_question_nums(plan) if not gated else set()
    for t in tickets:
        mine = [c for c in cases if _owned(c, t, tickets)]
        for a in plan_file.entries(t, "acs"):
            aid = results.ac_id(a)
            ex = plan_file.ac_exclusion(a)
            if not aid or not ex.present:
                continue
            covering = [c for c in mine if results.ac_key(aid) in results.case_acs(c)]
            if cov := [str(c.get("id") or "?") for c in covering]:
                said = (
                    f"{t['key']} {aid} is marked `excluded` but is also covered by {', '.join(cov)}: remove either "
                    "`excluded` or the case's `ac`"
                )
                ids = tuple(x for c in covering if (x := core.as_text(c.get("id")).strip()))
                out.append(plan_file.LintItem(said, "ac", cases=ids))
            elif not gated and (err := plan_file.exclusion_error(ex, rules, open_qs)):
                out.append(plan_file.LintItem(f"{t['key']} {aid} has invalid `excluded`: {err}", "ac"))
    return out


def _owned(c: JsonObj, t: JsonObj, tickets: list[JsonObj]) -> bool:
    """Case `c` is ticket `t`'s: it names it, or names none in a one-ticket plan."""
    named = plan_file.text(c.get("ticket")).strip().upper()
    return named == plan_file.key(t) or (not named and len(tickets) == 1)


def _case_warnings(plan: JsonObj, cases: list[JsonObj], tickets: list[JsonObj]) -> list[LintItem]:
    """A gated plan's case missing what the explorer runs it from, a case with no title, and a case tied to nothing. An AC's own route is not
    held against its cases: an AC's route is often where a setting is chosen, and its cases rightly check where the
    setting shows (3 of the 16 fixture-impact plans)."""
    out: list[LintItem] = []
    explore = plan_file.kind(plan) == "explore"  # its cases are hypotheses from the trace: tied to no AC
    gated = is_gated(plan) or explore
    for c in cases:
        cid = core.as_text(c.get("id")) or "a case"
        said: list[str] = []
        if gated and (missing := [f for f in CASE_FIELDS if not _filled(c.get(f))]):
            said.append(
                f"{cid} has no {', '.join(missing)}: the explorer runs a case from them (references/planning.md, Cases)"
            )
        if not _filled(c.get("title")):
            said.append(
                f"{cid} has no title: REPORT.md and the Jira comment name it by id alone (references/planning.md, Cases)"
            )
        if gated and not _filled(c.get("navigation")):
            said.append(
                f"{cid} has no navigation: REPORT.md's steps start on its page, so a reader new to the app can't find "
                "it (references/planning.md, Cases)"
            )
        tied = (
            results.case_acs(c) or _ids(c.get("impact_ids")) or _ids(c.get("risk_ids")) or _filled(c.get("rationale"))
        )
        if not tied and not explore:
            said.append(
                f"{cid} names no AC, impact entry or risk and has no rationale: tie it to one, or say why it is in scope"
            )
        out += [_one(c.get("id"), "quality", x) for x in said]
    return out


def _risk_warnings(plan: JsonObj, cases: list[JsonObj], tickets: list[JsonObj]) -> list[LintItem]:
    """Structured risks only (`tickets[].plan.risks` entries with an id): plain-text risks are never read."""
    out: list[LintItem] = []
    claims = {(workspace.flat(c.get("id")), r) for c in cases for r in _ids(c.get("risk_ids"))}
    known: set[str] = set()
    for t in tickets:
        own = o if isinstance(o := t.get("plan"), dict) else {}
        # a risk id is its ticket's: R1 of PROJ-1 is not R1 of PROJ-2 (found by audit), so its cases' claims alone
        mine = {
            (workspace.flat(c.get("id")), r)
            for c in cases
            if _ticket_of(c) == plan_file.key(t)
            for r in _ids(c.get("risk_ids"))
        }
        mine = mine if len(tickets) > 1 else claims
        for r in results.entries(own, "risks"):
            rid = core.as_text(r.get("id")).strip()
            if not rid:
                continue
            known.add(rid)
            named = _ids(r.get("covering_cases"))
            high = core.as_text(r.get("severity")).strip().lower() in ("high", "critical")
            if high and not named and not _filled(r.get("exclusion_reason")) and plan_file.kind(plan) != "analysis":
                said = f"{t['key']} risk {rid} is {r.get('severity')} and no case covers it: cover it, or give an exclusion_reason"
                out.append(plan_file.LintItem(said, "quality"))
            out += [
                _one(tc, "quality", f"risk {rid} names {tc}, whose risk_ids don't list {rid}: the two must agree")
                for tc in named
                if (tc, rid) not in mine
            ]
            out += [
                _one(tc, "quality", f"{tc} names risk {rid}, whose covering_cases don't list {tc}: the two must agree")
                for tc, x in sorted(mine)
                if x == rid and tc not in named
            ]
    out += [
        _one(tc, "quality", f"{tc} names risk {rid}, which no ticket's plan.risks lists")
        for tc, rid in sorted(claims)
        if known and rid not in known
    ]
    return out


def _trace_warnings(plan: JsonObj, run_dir: str | Path, tickets: list[JsonObj]) -> list[LintItem]:
    """An impact_map evidence label that is none, code names in a memory correction, and the saved walk's: a page named
    by its module route, a walk of another ticket or of an older HEAD."""
    return _of("", "quality", _trace_said(plan, run_dir, tickets))


def _trace_said(plan: JsonObj, run_dir: str | Path, tickets: list[JsonObj]) -> list[str]:
    out = []
    for x in (e for e in plan_file.entries(plan, "impact_map") if "evidence" in e):
        if core.as_text(x.get("evidence")).strip() not in EVIDENCE:
            out.append(
                f"{x.get('id') or 'an impact_map entry'} evidence {x.get('evidence')!r} is none of {', '.join(EVIDENCE)}"
            )
    rev = md.revision_hashes(plan.get("source_analysis"))
    for n, fix in enumerate(plan_file.corrections(plan), 1):
        text = fix.get("text") if isinstance(fix, dict) else fix
        if isinstance(text, str) and (names := _coded(text, rev)):
            out.append(
                f"memory correction {n} names code ({', '.join(names)}): the report shows it; write it in the app's own words"
            )
    walk = saved_walk.read(run_dir, plan_file.targets(plan))
    if walk.state != "saved":  # the impact map says an unreadable one is refused
        return out
    out += _module_routes(plan, walk.routes, tickets)
    keys = [plan_file.key(t) for t in tickets]
    if walk.ticket and keys and str(walk.ticket).strip().upper() not in keys:
        out.append(
            f"the saved walk was made for {walk.ticket}, not {', '.join(t['key'] for t in tickets)}: run qa-mem consumers again with --save"
        )
    if heads := walk.repo_heads:
        from . import trace_memory

        live = trace_memory.live_repo_meta([str(r) for r in heads])

        def moved(of: dict[str, str]) -> list[str]:
            return sorted(r for r, h in of.items() if (now := live.get(r, {}).get("head")) and now != h)

        # found by audit: of several routes' walks, the one to walk again is named (the joined heads are the oldest);
        # a route's walk, one or several, is walked again with --route (#224: one was sent to the change's walk)
        route_walk_path = run_folder.consumers_routes(Path()).as_posix()
        change_walk_path = run_folder.consumers(Path()).as_posix()
        for route, own in walk.walks.items():
            if gone := moved(own):
                out.append(
                    f"the saved walk of {route} is older than the HEAD of {', '.join(gone)}: run qa-mem consumers "
                    f"--route again with --save for it (overwrites only {route_walk_path}; plan.json and run results stay intact)"
                )
        if not walk.walks and (gone := moved(heads)):
            out.append(
                f"the saved walk is older than the HEAD of {', '.join(gone)}: run qa-mem consumers again with --save "
                f"(overwrites only {change_walk_path}; plan.json and run results stay intact)"
            )
    return out


def _module_routes(plan: JsonObj, walked: list[JsonObj], tickets: list[JsonObj]) -> list[str]:
    """Each module route of a page the saved walk reached (one with `shown_at`) that an AC, case, impact entry or
    ruled-out line of the plan names it by: a plan names a page by the route the app shows it at, its shell route (the
    one dispatch opens and run files name). Only a warning: the impact map counts either route as the page's."""
    shells = {}
    for r in walked:
        if at := impact_map.shown_at(r):
            shells.setdefault(core.norm_route(r.get("route")), at)
    if not shells:
        return []
    items = [(f"{t['key']} {results.ac_id(a) or 'AC'}", a) for t in tickets for a in plan_file.entries(t, "acs")]
    items += [(core.as_text(x.get("id")) or "a case", x) for x in plan_file.entries(plan, "cases")]
    items += [(core.as_text(x.get("id")) or "an impact_map entry", x) for x in plan_file.entries(plan, "impact_map")]
    items += [("a ruled_out line", x) for x in plan_file.entries(plan.get("source_analysis"), "ruled_out")]
    named: dict[str, list[str]] = {}
    for name, x in items:
        if (route := core.norm_route(x.get("route"))) in shells and name not in named.get(route, []):
            named.setdefault(route, []).append(name)
    out = []
    for route, names in named.items():
        who = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
        out.append(
            f"{who} name{'s' * (len(names) == 1)} {route}, the module route of a page the app shows at "
            f"{' and '.join(shells[route])}: write {' or '.join(shells[route])}"
        )
    return out


def _duplicates(cases: list[JsonObj]) -> list[LintItem]:
    """Cases alike to the letter, written apart: the same route, steps and expected result, or the same route, AC and
    title (never words in common: two boundary values are two cases)."""
    out: list[LintItem] = []
    seen: dict[tuple[str, ...], object] = {}
    for c in cases:
        route = core.norm_route(c.get("route"))
        for key in (
            ("steps", route, _norm(c.get("steps")), _norm(c.get("expected"))) if _filled(c.get("steps")) else None,
            ("title", route, _norm(sorted(results.case_acs(c))), _norm(c.get("title")))
            if _filled(c.get("title"))
            else None,
        ):
            if key is None:
                continue
            if key in seen and seen[key] != c.get("id"):
                said = f"{c.get('id')} repeats {seen[key]} ({'the same route, steps and expected result' if key[0] == 'steps' else 'the same route, AC and title'}): merge them"
                both = (core.as_text(c.get("id")).strip(), core.as_text(seen[key]).strip())
                out.append(plan_file.LintItem(said, "quality", cases=tuple(x for x in both if x)))
                break
            seen.setdefault(key, c.get("id"))
    return out
