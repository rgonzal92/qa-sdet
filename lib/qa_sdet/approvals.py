"""Run approvals (ADR 0007), the one reader of plan.json's `approvals` and its legacy `may_change`: the needed
approvals planning recorded and the user's decision on each (`read`, an `ApprovalItem` each), and what they say for one
dispatch (`for_cases`, a `Scoped`): the gate's refusals (ADR 0013, each a plan_file.LintItem), the brief's MAY CHANGE,
APPROVED SCOPE and DECLINED APPROVALS lines. One rule scopes all four: an item covers a dispatch when it names one of its
given cases, or names no case and one of its routes (an exploration's write on its page), or names neither. The plan
lint's refusals are the whole plan's but the decisions the run asks the user for (`standing_refusals`). Its edits of an
item take the raw plan plan_file's one writer (`edit`) gives. Imports core, plan_file, windows (a step's live device
effect) and workspace only."""

from __future__ import annotations

import re

from . import core, plan_file, windows, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from .contracts import JsonObj
    from .plan_file import LintItem
    from .safety_rules import RuleKinds


ACTIVE_KINDS = ("data_change", "operational")  # run approval kinds for new plans (target_scope retired, ADR 0007)
KINDS = ("data_change", "target_scope", "operational")  # accepted on read; read-only target_scope is auto-dropped
STATUSES = ("pending", "approved", "declined")  # planning writes pending; the run, the user's decision
DECIDED = ("approved", "declined")  # the statuses the user's decision leaves: a declined item never refuses
WRITE_KINDS = ("data_change", "operational")  # the approved kinds the brief's MAY CHANGE block passes on
# opening a create/edit form or dialog: free like a read while nothing is saved, unless a qa-rules.md line gates or
# bans it (safety_rules.FORM_KIND; ADR 0007 as amended: asked of every such case, it was a third of a run's questions)
OPEN_EDIT_FORM_RE = re.compile(
    r"\b(?:open|click|enter|launch|start|switch\s+to)\b[^.;]{0,60}\b(?:edit|create|new|add)\b[^.;]{0,40}"
    r"\b(?:form|modal|dialog|drawer|mode|panel|wizard)\b"
    r"|\b(?:click|press|tap|hit)\s+(?:the\s+|on\s+)?['\"](?:edit|create|new|add)[^'\"]{0,40}['\"]\s*"
    r"(?:button|link|icon)?(?:\s+to\s+open\b[^.;]{0,30})?"
    r"|\b(?:open|enter)\s+edit\s+mode\b",
    re.I,
)
QUOTED = r"(?:'[^'\n]{1,80}'|\"[^\"\n]{1,80}\")"  # a title or label a step quotes
CONTAINER = (
    r"(?:modal|dialog|drawer|form|tab|panel|section|page|header|title|label|tooltip|card|screen|view|column|badge|menu"
    r"|dropdown)"
)
COMMIT = (  # what makes a form's change stick: with none, Cancel undoes what a step typed
    r"save|submit|confirm|apply|delete|remove|deactivate|disable|export|send|sync|trigger|clear|assign|upload|import|"
    r"publish|archive|restore|reset|revoke|invite|override"
)
WRITE_STEP_RE = re.compile(  # a step that changes the app's data, or takes an action a rule may gate, once cleaned
    r"\bsetup:"
    r"|\bset\s+enabled\s+to\s+off\b|\bturn\s+(?:off|on)\b|\bopt[- ]out\b|\bexport(?:s|ed|ing)?\b"
    r"|\bsend\s+(?:an?\s+|the\s+)?(?:email|e-mail|sms|text|notification|alert|command|message|invite|test|report)s?\b"
    r"|\b(?:click|press|tap|hit)\s+(?:the\s+|on\s+)?['\"]?(?:send|apply|confirm)\b"
    r"|\bclear\s+(?:the\s+|an?\s+|all\s+)?(?:alarm|alert|event|override|schedule|queue|notification|assignment|device"
    r"|record|rule|lock|data|history)s?\b"
    r"|\badd\b[^.;]{0,40}?\band\s+(?:save|submit|confirm|apply)\b"
    # what is added, never its article (#178: `Add a filter` read the article `a` as what is added)
    r"|\badd\s+(?:(?:a|an|the)\s+)?(?:new\s+)?(?!(?:a|an|the|new)\b|filters?\b|columns?\b|tab\s+view\b|sorts?\b"
    r"|search\b|to\s+view\b)[a-z]\w*"
    r"|\b(?:issue|execute|run|dispatch|send)\s+(?:an?\s+|the\s+)?(?:(?:live|quick|device|field|control|direct)\s+)?"
    r"commands?\b"
    r"|\b(?:create|save|edit|update|modify|delete|remove|upload|import|submit|publish|archive|restore|reset|revoke"
    r"|invite|override|deactivate|disable|enable|toggle|assign|unassign|trigger|resync|synchronize|sync|reboot"
    r"|power[- ]?cycle)\b",
    re.I,
)
# a clause of a step (_device_cue), and one that only reads: a device effect it names is what it looks at
STEP_CLAUSE_RE = re.compile(r"[,;]\s*|[.:]\s+|\s+(?:and|then)\s+", re.I)
READ_CLAUSE_RE = re.compile(
    r"\s*(?:open|view|navigate|go\s+to|inspect|see|find|search|filter|sort|hover|scroll|look|count|read|list|browse"
    r"|expand|collapse|note|observe|check|verify|ensure|expect)\b",
    re.I,
)
# what a live device effect acts on (windows.is_live_device_effect also reads a task due during the run, which a step
# like `Run the search in the test tenant` only sounds like)
DEVICE_WORD_RE = re.compile(
    r"\b(?:device|controller|receiver|unit|firmware|field|command|mode|task|schedule|job)s?\b", re.I
)
SOFT_WRITES = ("edit", "create", "update", "modify")  # opening a form and typing in it: Cancel undoes them
_ROUTE_PART_RE = re.compile(r"[^A-Za-z]+")


def _route_said(m: re.Match[str]) -> str:
    """A route a step names, as a step reads it: only the words of it that act at once (`/zones/import`: choosing a
    file there saves rows), never a form's (`/devices/edit/7`, #178) nor a page's name."""
    acts = [w for w in _ROUTE_PART_RE.split(m.group(0)) if w and WRITE_STEP_RE.fullmatch(w)]
    return " " + " ".join(w for w in acts if w.lower() not in SOFT_WRITES) + " "


# what a step only opens, reads or undoes, dropped before WRITE_STEP_RE reads it (found live: a modal's title, a
# filter toggle and a cancelled edit each read as a write, while deactivate, export and send were missed)
SCRUBS: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = tuple(
    (re.compile(p, re.I), to)
    for p, to in (
        (rf"\b((?:open|inspect|view|hover(?:\s+over)?|see|find|navigate\s+to|go\s+to)\s+(?:the\s+)?){QUOTED}", r"\1"),
        (rf"{QUOTED}(?=\s+{CONTAINER}\b)", " "),
        (rf"{QUOTED}(?=\s+(?:button|link|icon)\s+(?:to\s+open|that\s+opens|opens)\b)", " "),
        (
            r"\btoggle\s+(?:the\s+)?(?:quick\s+)?(?:filters?|dark\s+mode|light\s+mode|theme|columns?|sidebar|drawer"
            r"|panel|preview|sort(?:ing)?|view|details|expand|collapse|visibility|legend|map|layer|menu|dropdown"
            r"|search|group(?:ing)?|compact|grid|list|show/hide)\b",
            " ",
        ),
        (
            r"\b(?:close|inspect|view|navigate\s+to|go\s+to|hover(?:\s+over)?)\s+(?:the\s+)?(?:edit|create|new"
            r"|delete|add)\s+(?:form|modal|dialog|drawer|page|view|screen|panel|tab)\b",
            " ",
        ),
        (
            r"\b(?:is|are|stays|remains|appears|becomes|was|were)\s+(?:still\s+)?(?:not\s+)?(?:disabled|enabled|hidden"
            r"|visible|shown|saved|unchanged|created|deleted|exported|sent|updated)\b",
            " ",
        ),
        (
            r"\b(?:nothing|not|never)\s+(?:is\s+|gets\s+|was\s+|been\s+)?(?:saved|created|edited|deleted|sent|exported"
            r"|updated|removed)\b",
            " ",
        ),
        (r"\bwithout\s+saving\b|\bdo\s+not\s+save\b|\bdon'?t\s+save\b|\bdiscard\w*", " "),
        (r"\bin\s+sync\b", " "),
        (
            r"\b(?:sync|synchroni[sz]\w*)\s+(?:option|mode|setting|type|status|state|column|field|value|filter"
            r"|dropdown|indicator|badge|label|header|section|tab|view|panel|source|interval|method|schedule|policy)s?\b",
            " ",
        ),
        (
            r"\b(?:disabled|enabled)\s+(?:button|state|badge|field|input|control|tab|alarm|receiver|device|record"
            r"|rule|schedule|flag|option|item|row|entry)s?\b",
            " ",
        ),
        (
            r"\b(?:create|save|edit|update|delete|remove|export|import|upload|submit|deactivate|disable|enable|assign"
            r"|sync)\s+(?:permission|access|role|title|label|header)s?\b",
            " ",
        ),
        (r"\bwait\s+for\b[^.;]{0,80}", " "),  # a passive wait is CONDITIONAL_RE's and WAIT_RE's
        # #178: what only names a page, a record or a tab is no verb: a route (`/devices/edit/7`), a search, filter or
        # sort term (`Search for 'delete'`), a record's quoted name (`the device name 'Reset Test Unit'`) and the name
        # of a tab, column or menu (`the Export tab`, `the Manual mode tab`)
        (r"(?<![\w/])/[\w./:?=&%#-]+", _route_said),
        (
            rf"\b((?:search|filter|sort|group)\w*(?:\s+\w+){{0,2}}?\s+(?:by|for|on)\s+)"
            rf"(?:{QUOTED}|[\w-]+(?:\s+(?!(?:and|then|or)\b)[\w-]+)?)",
            r"\1",
        ),
        (
            r"\b((?:device|record|zone|row|item|user|report|group|tenant|controller|receiver|unit|site|schedule|file"
            rf"|account|agency)s?\s+(?:name\s+|named\s+|called\s+|titled\s+)?){QUOTED}",
            r"\1",
        ),
        (
            # never a page's or a panel's: an import page is where an import happens (a recorded plan's)
            r"(?<=\bthe\s)(?:[\w-]+\s+){1,2}?(?=(?:tab|column|header|heading|title|label|tooltip|badge|menu|dropdown"
            r"|filter|history|log|card)s?\b)",
            " ",
        ),
    )
)
CLICK_RE = re.compile(r"\b(?:click|press|tap|hit|select|choose|use)\b", re.I)
NAMED_CONTROL_RE = re.compile(  # `Save button` in a step that clicks nothing: a control it only looks at
    r"\b(?:create|save|edit|update|delete|remove|export|import|upload|submit|deactivate|disable|enable|assign|sync"
    r"|send|apply|confirm)\s+(?:button|icon|link|tab|menu|option|item)s?\b",
    re.I,
)
ASSERT_RE = re.compile(r"\s*(?:verify|confirm|check|assert|ensure|observe|inspect|read|note|expect|see)\b", re.I)
_PRESS = rf"(?:click|press|tap|hit|select|choose)\s+(?:the\s+|on\s+)?['\"]?(?:{COMMIT}|edit|create|new|add|reboot)"
CHAINED_RE = re.compile(  # an assertion step that goes on to change something: `Verify X, then click Save`
    # after a `;`, a sentence's end or `then`/`and`: a press of a committing control, or a change's verb (#173: only
    # `click` was known, and a sentence break none); after a `:`, a press alone (`Verify the label reads: Save changes`)
    rf"(?:;|[.!](?=\s)|,?\s+(?:then|and))\s+(?=(?:then\s+)?(?:{_PRESS}|open\s+(?:the\s+)?(?:edit|create|new|add)"
    r"|create|save|delete|remove|deactivate|disable|export|send|sync|trigger|clear|assign|upload|import|submit"
    rf"|reboot)\b)|:\s+(?={_PRESS}\b)",
    re.I,
)
CANCEL_RE = re.compile(  # a step that leaves a form with nothing saved, as a plan words it
    r"\b(?:click|press|tap|hit|choose|select)\s+(?:the\s+|on\s+)?['\"]?(?:cancel|close|esc(?:ape)?)\b"
    r"|\b(?:cancel|close|dismiss)\s+(?:the\s+)?(?:\w+\s+)?(?:form|modal|dialog|drawer|wizard)\b"
    r"|\b(?:exit|leave)\s+edit\s+mode\b|\bwithout\s+saving\b",
    re.I,
)
COMMIT_RE = re.compile(rf"\b(?:{COMMIT})\b", re.I)
PREREQ_WRITE_RE = re.compile(  # a prerequisite written as an order: something the run would do, not find
    r"\s*(?:create|save|delete|deactivate|disable|export|send|sync|trigger|clear|assign|upload|import"
    r"|run\s+(?:a\s+|the\s+)?command)\b",
    re.I,
)
PASSIVE_RE = re.compile(r"\b(?:role|permission|access|flag|already|exists?|must\s+be|has|is|are)\b", re.I)
# Capitalized two-word UI option/label naming Sync (`Time Sync`, `Auto Sync`, `Sync Source`) is a label, not a sync
# action; imperative verbs (`Click Sync`, `Trigger Sync`, `Force Sync`) and targets (`Sync Now`, `Sync All`) stay one.
_SYNC_VERBS = r"Click|Press|Tap|Hit|Trigger|Run|Execute|Perform|Start|Force|Manual|Full|Retry|Initiate|Do|To|And|Then"
_SYNC_ACT_NEXT = r"Now|All|Device|Devices|Receiver|Receivers|Controller|Controllers|Record|Records|Data|Schedule|Schedules|Unit|Units|Node|Nodes|Target|Targets"
UI_SYNC_LABEL_RE = re.compile(
    rf"(?<!\w)(?:(?!\b(?:{_SYNC_VERBS})\b)[A-Z][A-Za-z0-9-]*\s+Sync\b"
    rf"|\bSync\s+(?!\b(?:{_SYNC_ACT_NEXT})\b)[A-Z][A-Za-z0-9-]*)"
)
PLACEHOLDER_RE = re.compile(  # a target or parameter value nobody filled in (fullmatch)
    # a TBD, whatever it adds (`TBD - ask user`, #238)
    r"\s*(?:tbd|tbc|to\s+be\s+(?:confirmed|decided|determined))\b.*"
    # a blank word or mark, its end punctuation allowed (`TBD.`, `n.a.`, `[window]`, `-`, `...`); never the scrub's
    # `[REDACTED]`: a masked value is filled, and the gate reads the plan's scrubbed copy
    r"|\s*(?:\?+|<[^>]*>|\[(?!REDACTED)[^\]]*\]|\{[^}]*\}|none|n\.?\s*/?\s*a\.?|unknown|unspecified|fill\s+in|-+|[–—]"
    r"|\.{2,}|…)?[\s.!?,;:]*",
    re.I,
)
# a target that names something concrete: a qa-sdet- record, a quoted name, a route, or any digit (an id, a number)
CONCRETE_RE = re.compile(r"qa-sdet-|'[^']{2,}'|\"[^\"]{2,}\"|(?<![A-Za-z])/\S|\d")
SELECTOR_RE = re.compile(  # an indefinite pick of a kind: `one approved QA receiver`, `an existing device`
    r"(?:one|any|some|an?|first|either|another|other|whichever)\s+(?:(?:approved|existing|enabled|disabled|valid|"
    r"eligible|available|standalone|ungrouped|active|inactive|sample|random|default|test|qa|matching|selected|"
    r"suitable|other|second)\s+)*[a-z][a-z0-9/_ -]*",
    re.I,
)
VAGUE_RE = re.compile(  # what makes such a pick the explorer's guess, not the user's choice
    r"^(?:one|any|some|first|either|whichever)\b|\b(?:first\s+available|any\s+available|any\s+eligible|"
    r"an?\s+(?:existing|approved|enabled|disabled|ungrouped|standalone|valid|sample|test|qa))\b",
    re.I,
)
MAY_CHANGE_LINES = 20  # the most MAY CHANGE lines a brief passes on to its explorer
# a case's `precheck_override`: the user chose to run it read-only and accept BLOCKED (precheck's live checks; here so
# the brief's scoping reads it too): it carries no approval, and a batch's end or its block's end clears it
OVERRIDE_ACCEPT_BLOCKED = "accept_blocked"
DOC = "references/run-setup.md, Run approvals"  # where the gate's refusals send the coordinator


@core.record
class ApprovalItem:
    """One needed approval of a plan's `approvals.items`, read leniently: '' or [] for what it lacks."""

    id: str  # APR-<n> as written, else APR-<its place>
    kind: str  # one of KINDS as written, else what was written
    summary: str  # the action, in the user's words
    target: str  # the record, device, tenant or page it acts on
    cases: list[str]  # the case ids that need it
    routes: list[str]  # with no cases, the pages it is for (an exploration's), as written: compared by workspace.covers
    parameters: dict[str, str]  # what its safety rule asks for (window, baseline, cleanup...), each value on one line
    rule: str  # the safety rule that gates it, '' for none
    status: str  # one of STATUSES as written, else what was written
    missing_params: list[str]  # the parameters whose value is blank or a placeholder (PLACEHOLDER_RE)
    bad_scope: tuple[str, ...] = ()  # malformed scoping fields (`cases` and/or `routes`): refuses dispatch, covers none


@core.record
class PlanApprovals:
    """A plan's `approvals`, read without raising (read)."""

    present: bool  # the plan has an `approvals` key
    reviewed: bool | None  # `approvals.reviewed` when it is true or false, else None
    items: list[ApprovalItem]  # each object of `approvals.items`, in order
    malformed: list[str]  # what of the block can't be read as written, each a phrase the plan lint says


@core.record
class Scoped:
    """What a plan's run approvals say for one dispatch's given cases (for_cases): every list in the order written."""

    refusals: list[LintItem]  # the dispatch gate's (ADR 0013's fourth refusal), each one it names
    may_change: list[str]  # the legacy `may_change` lines, then the approved data-change and operational items' lines
    scope: list[str]  # the approved target-scope items' lines (legacy non-read-only or view-ban only)
    declined: list[str]  # the declined items' lines, each after the cases it blocks
    dropped: tuple[ApprovalItem, ...] = ()  # legacy read-only target_scope items auto-dropped (ADR 0007)
    # each given case run read-only (precheck_override), with the items it does not carry: `TC-1: <line>; <line>`
    read_only: tuple[str, ...] = ()


def step_acts(step: str) -> str:
    """What a step does, for WRITE_STEP_RE: a pure check (`Verify Save is disabled`) is nothing unless it goes on to
    change something, and the titles it opens, the toggles that only change a view, the states it reads and a control
    it only looks at are dropped."""
    if ASSERT_RE.match(step):
        if not (m := CHAINED_RE.search(step)):
            return ""
        step = step[m.end() :]
    step = UI_SYNC_LABEL_RE.sub(" ", step)
    for pattern, to in SCRUBS:
        step = pattern.sub(to, step)
    return step if CLICK_RE.search(step) else NAMED_CONTROL_RE.sub(" ", step)


def prereq_cue(prereqs: Iterable[str]) -> str:
    """A prerequisite that is an order (`Setup: create record qa-sdet-1`, `Create zone 7`), not a state the case finds
    (`Role: editor`, `Record exists`, `Setup: zone 7 exists`): the first, as written, or ''."""
    for part in (p for text in prereqs for p in text.split(";")):
        _, setup, after = part.lower().rpartition("setup:")
        if (m := PREREQ_WRITE_RE.match(after)) and not PASSIVE_RE.search(after):
            return ("setup: " if setup else "") + " ".join(m.group(0).split())
    return ""


def open_edit_form_cue(steps: Iterable[str]) -> str:
    """First cue that a case opens a create/edit form or dialog, or '': an action only a qa-rules.md line gates."""
    for s in steps:
        if ASSERT_RE.match(s):
            if not (cm := CHAINED_RE.search(s)):
                continue
            s = s[cm.end() :]
        if m := OPEN_EDIT_FORM_RE.search(s):
            return " ".join(m.group(0).lower().split())
    return ""


def write_cue(steps: list[str], waived: Iterable[str] = ()) -> str:
    """The first change `steps` make, as written (lower case), or ''. What a form's Cancel undoes is none: steps that
    cancel and never commit only typed. Nor is a cue one of the `waived` patterns names (plan_lint: an action
    qa-rules.md lets the run take without approval)."""
    acts = [step_acts(s) for s in steps]
    cancel_only = any(CANCEL_RE.search(s) for s in steps) and not any(COMMIT_RE.search(a) for a in acts)
    for act in acts:
        for cue in [" ".join(m.group(0).lower().split()) for m in WRITE_STEP_RE.finditer(act)] + _device_cues(act):
            if any(re.search(w, cue, re.I) for w in waived):
                continue
            if not (cancel_only and (cue in SOFT_WRITES or cue.startswith("add "))):
                return cue
    return ""


def _device_cues(act: str) -> list[str]:
    """Each clause of a step (as step_acts leaves it) that has a device do something live (#173: GLOSSARY, Live device
    effect: a live or quick command, a device upload or download, a control-mode change), as written (lower case):
    a clause that acts, never one that only reads (READ_CLAUSE_RE), on what a device effect acts on (DEVICE_WORD_RE)."""
    return [
        core.short(" ".join(c.lower().split()), 60)
        for c in STEP_CLAUSE_RE.split(act)
        if c.strip() and not READ_CLAUSE_RE.match(c) and DEVICE_WORD_RE.search(c) and windows.is_live_device_effect(c)
    ]


def case_is_read_only(case: JsonObj) -> bool:
    """Whether `case`'s steps and prerequisites change nothing: no write (write_cue: a form opened and left with
    nothing saved is none) and no prerequisite that is an order."""
    if write_cue(plan_file.texts(case.get("steps"))):
        return False
    return not prereq_cue(plan_file.texts(case.get("prerequisites")))


def is_read_only_target_scope(item: ApprovalItem, plan: JsonObj, rules: RuleKinds | None = None) -> bool:
    """Whether a legacy `target_scope` item covers only read-only cases and qa-rules.md (`rules`, safety_rules.read)
    bans no viewing."""
    if item.kind != "target_scope" or (rules is not None and rules.view_ban):
        return False
    all_cases = plan_file.entries(plan, "cases")
    if item.cases:
        want = set(item.cases)
        covered = [c for c in all_cases if workspace.flat(c.get("id")) in want]
    elif item.routes:
        covered = [c for c in all_cases if (r := workspace.flat(c.get("route"))) and workspace.covers(item.routes, [r])]
    else:
        covered = all_cases
    return bool(covered) and all(case_is_read_only(c) for c in covered)


def skeleton(reviewed: bool = False) -> JsonObj:
    """A new plan's approvals block: prep's plan skeleton (planning records needed approvals; the run decides), or a
    new exploration's (`reviewed`: nothing to decide until the run adds an item for a page)."""
    return {"approvals": {"reviewed": reviewed, "items": []}}


def mark_reviewed_if_clear(plan_raw: JsonObj) -> None:
    """Mark `plan_raw`'s approvals block `reviewed: true` when no item remains `pending`."""
    block = plan_raw.get("approvals")
    if not isinstance(block, dict):
        return
    items = [x for x in (block.get("items") or []) if isinstance(x, dict)]
    if not any(workspace.flat(x.get("status")).lower() == "pending" for x in items):
        block["reviewed"] = True


def decline_for_cases(plan_raw: JsonObj, cases: Iterable[str]) -> None:
    """Mark any approval item whose cases are all in `cases` as `declined`, then mark `reviewed: true` if clear."""
    case_set = {workspace.flat(x) for x in cases if workspace.flat(x)}
    block = plan_raw.get("approvals")
    if isinstance(block, dict) and isinstance(block.get("items"), list):
        for it in block["items"]:
            if isinstance(it, dict):
                icases = [workspace.flat(x) for x in (it.get("cases") or []) if workspace.flat(x)]
                if icases and all(x in case_set for x in icases):
                    it["status"] = "declined"
        mark_reviewed_if_clear(plan_raw)


def upsert_item(plan_raw: JsonObj, patch: JsonObj, *, reviewed: bool = True) -> None:
    """Insert or replace one approval item by id in `plan_raw`, setting `reviewed` (resolution_plans.apply)."""
    block = plan_raw.get("approvals")
    if not isinstance(block, dict):
        block = {"reviewed": reviewed, "items": []}
        plan_raw["approvals"] = block
    items = block.get("items")
    if not isinstance(items, list):
        items = []
        block["items"] = items
    pid = workspace.flat(patch.get("id")).upper()
    replaced = False
    for idx, it in enumerate(items):
        if isinstance(it, dict) and workspace.flat(it.get("id")).upper() == pid:
            items[idx] = {**it, **patch}
            replaced = True
            break
    if not replaced:
        items.append(dict(patch))
    if reviewed:
        block["reviewed"] = True


def overridden(case: JsonObj) -> bool:
    """The case runs read-only and accepts BLOCKED (`precheck_override: "accept_blocked"`): no live check or clock of it
    refuses dispatch, and it carries none of its approvals (for_cases)."""
    return workspace.flat(case.get("precheck_override")).lower() == OVERRIDE_ACCEPT_BLOCKED


def read_only_ids(plan: JsonObj) -> set[str]:
    """The ids of the plan's cases that run read-only (overridden)."""
    return {cid for c in plan_file.entries(plan, "cases") if overridden(c) and (cid := workspace.flat(c.get("id")))}


def clear_overrides(plan_raw: JsonObj, case_ids: Iterable[str] | None = None) -> bool:
    """Drop `precheck_override` from the cases `case_ids` names (None: every case) of the raw plan; whether it did."""
    want = None if case_ids is None else {workspace.flat(x) for x in case_ids}
    hit = [
        c
        for c in plan_file.entries(plan_raw, "cases")
        if "precheck_override" in c and (want is None or workspace.flat(c.get("id")) in want)
    ]
    for c in hit:
        del c["precheck_override"]
    return bool(hit)


def reset_run_approvals(run: str | Path) -> bool:
    """A batch of pages ended (ADR 0007): plan.json's decisions go back to pending (`reviewed` false, each approved or
    declined item pending, its parameters, target, cases and routes kept), and a case's `precheck_override` is dropped
    (the user decides again whether it runs read-only), so the next run asks the user again. A new exploration's empty
    reviewed block, and a plan with no `approvals`, keep their approvals as they are. Whether it wrote."""

    def reset(plan: JsonObj) -> bool:
        return clear_overrides(plan) | reset_block(plan)

    def reset_block(plan: JsonObj) -> bool:
        block = plan.get("approvals")
        if not isinstance(block, dict):
            return False
        items = (
            [i for i in block.get("items") or [] if isinstance(i, dict)] if isinstance(block.get("items"), list) else []
        )
        if plan_file.kind(plan) == "explore" and not items:
            return False
        decided = [i for i in items if i.get("status") in DECIDED]
        if block.get("reviewed") is not True and not decided:
            return False
        block["reviewed"] = False
        for i in decided:
            i["status"] = "pending"
        return True

    return plan_file.edit(run, reset)  # the raw plan: written back whole, never its scrubbed copy


def present(plan: JsonObj) -> bool:
    """Whether the plan has run approvals at all: an explore plan is gated on them only once it has (ADR 0007)."""
    return "approvals" in plan


def read(plan: JsonObj) -> PlanApprovals:
    """The plan's run approvals (ADR 0007): the needed approvals planning recorded and the user's decision on each."""
    if "approvals" not in plan:
        return PlanApprovals(False, None, [], [])
    v = plan["approvals"]
    if not isinstance(v, dict):
        return PlanApprovals(True, None, [], ["`approvals` must be an object with `reviewed` and `items`"])
    reviewed = r if isinstance(r := v.get("reviewed"), bool) else None
    bad = [] if reviewed is not None else ["`approvals.reviewed` must be true or false"]
    raw = v.get("items", [])
    if not isinstance(raw, list):
        return PlanApprovals(True, reviewed, [], [*bad, "`approvals.items` must be a list of objects"])
    items = []
    for n, x in enumerate(raw, 1):
        if not isinstance(x, dict):
            bad.append(f"approval item {n} must be an object")
            continue
        it, said = _item(x, n)
        items.append(it)
        bad += [f"{it.id}: {s}" for s in said]
    return PlanApprovals(True, reviewed, items, bad)


def _item(x: JsonObj, n: int) -> tuple[ApprovalItem, list[str]]:
    """One item of `approvals.items` and what of it can't be read as written."""
    flat = workspace.flat
    said = []
    kind, status = flat(x.get("kind")), flat(x.get("status"))
    if kind not in KINDS:
        said.append(f"`kind` must be one of {', '.join(KINDS)}")
    if status not in STATUSES:
        said.append(f"`status` must be one of {', '.join(STATUSES)}")
    cases, routes = x.get("cases", []), x.get("routes", [])
    cases_bad = not isinstance(cases, list) or any(not isinstance(c, str) or not c.strip() for c in cases)
    routes_bad = not isinstance(routes, list) or any(not isinstance(r, str) or not r.strip() for r in routes)
    if cases_bad:
        said.append("`cases` must be a list of case ids")
    if routes_bad:
        said.append("`routes` must be a list of routes")
    params = x.get("parameters", {})
    if not isinstance(params, dict):
        said.append("`parameters` must be an object")
    values = {str(k): flat(p) for k, p in (params.items() if isinstance(params, dict) else ())}
    item = ApprovalItem(
        id=flat(x.get("id")) or f"APR-{n}",
        kind=kind,
        summary=flat(x.get("summary")),
        target=flat(x.get("target")),
        cases=[c for c in map(flat, cases if isinstance(cases, list) else []) if c],
        routes=[r for r in map(workspace.flat, routes if isinstance(routes, list) else []) if r],
        parameters=values,
        rule=flat(x.get("rule")),
        status=status,
        missing_params=[k for k, p in values.items() if is_placeholder(p)],
        bad_scope=tuple(f for f, bad in (("cases", cases_bad), ("routes", routes_bad)) if bad),
    )
    return item, said


def is_placeholder(value: str) -> bool:
    """Whether a target or parameter value is blank or a placeholder nobody filled in (PLACEHOLDER_RE)."""
    return bool(PLACEHOLDER_RE.fullmatch(value))


def is_vague_target(target: str) -> bool:
    """Whether an item's target picks a record by kind alone (`One approved QA receiver`, `Any enabled alarm
    definition`): the explorer would choose it, not the user. A target naming anything concrete (CONCRETE_RE), and a
    blank or placeholder one, is not vague. Found live: such targets passed the gate and the runs ended BLOCKED."""
    t = workspace.flat(target)
    if not t or is_placeholder(t) or CONCRETE_RE.search(t):
        return False
    return bool(SELECTOR_RE.fullmatch(t) and VAGUE_RE.search(t))


def line(item: ApprovalItem) -> str:
    """One approval as the brief and the handoff say it: its summary, then its target, parameters and rule, each part
    at most LINE_CHARS characters (the line as a whole is not cut: a rule's parameter must reach the explorer)."""
    cut = lambda s: core.short(s, workspace.LINE_CHARS)
    parts = [f"target: {cut(item.target)}"] if item.target else []
    parts += [f"{cut(k)}: {cut(v)}" for k, v in item.parameters.items()]
    parts += [f"rule: {cut(item.rule)}"] if item.rule else []
    head = cut(item.summary) or item.id
    return f"{head} ({'; '.join(parts)})" if parts else head


def for_cases(
    plan: JsonObj,
    given_ids: Iterable[str] | None,
    routes: Iterable[str] = (),
    *,
    rules: RuleKinds | None = None,
) -> Scoped:
    """What the plan's run approvals say for a dispatch of the cases `given_ids` on the page `routes` names (None: the
    whole plan, as the plan lint and the handoff read it). An item covers the dispatch when it names one of those
    cases, or names no case and one of `routes`, or names neither; the legacy `may_change` lines name neither, so they
    reach every brief. Legacy `target_scope` items whose covered cases are read-only are auto-dropped (returned in
    `dropped`, omitted from refusals/scope/declined) unless qa-rules.md (`rules`, safety_rules.read) explicitly
    forbids viewing (ADR 0007). A given case that runs read-only (overridden) is no case of the dispatch: an item only
    such cases name is in none of its lines but `read_only` (found by the audit: its reboot reached MAY CHANGE)."""
    a = read(plan)
    active, dropped = _active(plan, a, given_ids, routes, rules)
    return Scoped(
        refusals=_refusals(a, active),
        may_change=_changes(plan, active)[:MAY_CHANGE_LINES],
        scope=list(dict.fromkeys(line(i) for i in active if i.status == "approved" and i.kind == "target_scope")),
        declined=[  # led by its cases, else by an exploration's pages (found by audit: it named neither)
            (f"{', '.join(named)}: " if (named := i.cases or i.routes) else "") + line(i)
            for i in active
            if i.status == "declined"
        ],
        dropped=dropped,
        read_only=_read_only_said(plan, a, given_ids, active),
    )


def _read_only_said(
    plan: JsonObj, a: PlanApprovals, given_ids: Iterable[str] | None, active: list[ApprovalItem]
) -> tuple[str, ...]:
    """Each given case that runs read-only, with the items naming it that the dispatch does not carry (Scoped)."""
    if given_ids is None:
        return ()
    off = read_only_ids(plan)
    kept = {id(i) for i in active}
    out = []
    for cid in dict.fromkeys(workspace.flat(x) for x in given_ids):
        if cid in off:
            held = [line(i) for i in a.items if cid in i.cases and id(i) not in kept and not i.bad_scope]
            out.append(f"{cid}: " + "; ".join(held) if held else cid)
    return tuple(out)


def carried(
    plan: JsonObj, given_ids: Iterable[str] | None, routes: Iterable[str] = (), *, held: Iterable[str] = ()
) -> list[ApprovalItem]:
    """The approved items a dispatch of the cases `given_ids` (None: every case) on `routes` carries: for_cases'
    scoping, less the cases that run read-only and `held` (precheck's recorded BLOCKED), as the dispatch gate's clock
    reads them (precheck.time_refusals)."""
    off = read_only_ids(plan) | {workspace.flat(x) for x in held}
    ids = None if given_ids is None else {workspace.flat(x) for x in given_ids} - off
    mine = _mine(read(plan).items, ids, list(routes))
    return [i for i in mine if i.status == "approved" and not (i.cases and set(i.cases) <= off)]


def standing_refusals(plan: JsonObj, rules: RuleKinds | None = None) -> list[LintItem]:
    """What the gate refuses some dispatch of the plan for (for_cases of it all), but the decisions the run asks the
    user for: `reviewed: false` and a `pending` item are planning's normal state, and reset_run_approvals puts a ticket
    plan back there between runs (ADR 0013, amended 2026-12-07). The plan lint says these; the gate, all."""
    a = read(plan)
    return _refusals(a, _active(plan, a, None, (), rules)[0], asked=False)


def _active(
    plan: JsonObj, a: PlanApprovals, given_ids: Iterable[str] | None, routes: Iterable[str], rules: RuleKinds | None
) -> tuple[list[ApprovalItem], tuple[ApprovalItem, ...]]:
    """(The items of `a` that cover a dispatch of `given_ids` on `routes` (_mine), the legacy read-only target_scope
    items among them auto-dropped (ADR 0007)): for_cases' scoping. A given case that runs read-only is none of it."""
    ids = None if given_ids is None else set(given_ids) - read_only_ids(plan)
    mine = _mine(a.items, ids, list(routes))
    dropped = tuple(i for i in mine if is_read_only_target_scope(i, plan, rules))
    dropped_ids = {id(i) for i in dropped}
    return [i for i in mine if id(i) not in dropped_ids], dropped


def _mine(items: list[ApprovalItem], ids: set[str] | None, routes: list[str]) -> list[ApprovalItem]:
    """for_cases' scoping rule: the items that cover a dispatch of the cases `ids` (None: every item) on `routes`.
    An item with a malformed `cases` or `routes` field covers nothing (never leaks into MAY CHANGE; _refusals refuses)."""
    return [
        i
        for i in items
        if not i.bad_scope
        and (ids is None or (ids & set(i.cases) if i.cases else not i.routes or workspace.covers(i.routes, routes)))
    ]


def _changes(plan: JsonObj, mine: list[ApprovalItem]) -> list[str]:
    """The legacy `may_change` lines, then the approved data-change and operational items of `mine`, each once and
    before the MAY_CHANGE_LINES cap."""
    writes = [line(i) for i in mine if i.status == "approved" and i.kind in WRITE_KINDS]
    return list(dict.fromkeys(may_change_lines(plan) + writes))


def _refusals(a: PlanApprovals, mine: list[ApprovalItem], *, asked: bool = True) -> list[LintItem]:
    """ADR 0013's fourth refusal: no `approvals`, `approvals.reviewed` not true, or an item of the dispatch (`mine`)
    still undecided, or approved with no target, a placeholder target or a parameter left blank. A declined item never
    refuses: the brief passes it on and its cases block. `asked` False leaves out `reviewed: false` and a `pending` item,
    the decisions the run asks for (standing_refusals)."""
    said = lambda text, cases=(): plan_file.LintItem(text, "approval", refuses=True, cases=tuple(cases))
    if not a.present:
        return [
            said(f"`approvals` is missing: the run asks the user about each needed approval and records it ({DOC})")
        ]
    out = []
    if a.reviewed is not True and (asked or a.reviewed is not False):
        out.append(said(f"`approvals.reviewed` is not true: the run's approval review has not happened ({DOC})"))
    for i in a.items:
        if i.bad_scope:
            name = f"{i.id} ({core.short(i.summary, 60) or i.kind or '?'})"
            fields = " and ".join(f"`{f}`" for f in i.bad_scope)
            out.append(
                said(f"{name} has malformed {fields}: give a list of strings so dispatch knows which pages it covers")
            )
    for i in mine:
        name = f"{i.id} ({core.short(i.summary, 60) or i.kind or '?'})"
        if i.status not in DECIDED:
            if asked or i.status != "pending":
                out.append(said(f"{name} is {i.status or 'undecided'}: ask the user to approve or decline it", i.cases))
        elif i.status == "approved" and not i.target:
            out.append(said(f"{name} is approved with no `target`: name what it acts on", i.cases))
        elif i.status == "approved" and is_placeholder(i.target):
            out.append(
                said(
                    f"{name} is approved with placeholder `target` ({core.short(i.target, 40)}): name what it acts on",
                    i.cases,
                )
            )
        elif i.status == "approved" and i.missing_params:
            out.append(
                said(
                    f"{name} is approved with no value for {', '.join(i.missing_params)}: ask the user for it", i.cases
                )
            )
    return out


def may_change_lines(plan: JsonObj) -> list[str]:
    """The plan's legacy `may_change` lines as a brief reads them: they name no case and no route, so every brief of
    the folder gets them (for_cases)."""
    return workspace.plain_lines(_may_change_items(plan))


def may_change_unreadable(plan: JsonObj) -> bool:
    """Whether the plan's legacy `may_change` holds anything but plain lines: `none`, a number or an object approves
    nothing, and the plan lint says so. Found live: an explorer whose case lacked its precondition created a shared
    record nobody had approved; the plan's test data and the charter said otherwise and bound nothing."""
    v = plan.get("may_change")
    items = _may_change_items(plan)
    return not isinstance(v, (list, type(None))) or len(workspace.plain_lines(items)) != len(items)


def may_change_cut(plan: JsonObj, aliases: dict[str, str] | None = None) -> tuple[int, int]:
    """(How many change lines (the legacy lines and the approved writes) of the plan's fullest brief come after the
    first MAY_CHANGE_LINES: no brief passes them on; how many of the `may_change` lines it does pass on are longer than
    LINE_CHARS characters: it passes on only their start.) A brief is one page's cases, scoped as for_cases scopes them
    (found by the code audit: the whole plan's approvals were counted, so 25 of one case each, 5 a page, read as cut),
    an exploration's target page with no case too: its items name it in `routes`; a plan of no page: every item.
    `aliases` ({module route: the shell route it is shown at}, from the code map: its caller holds the DB) makes one
    page of both spellings, as dispatch does."""
    lines = workspace.full_lines(_may_change_items(plan))
    items, pages = read(plan).items, {}
    aliases = aliases or {}

    def page(route: object) -> tuple[set[str], list[str]]:
        path, query = core.route_key(route)
        shown = aliases.get(path, path)
        ids, routes = pages.setdefault((shown, query), (set(), []))
        q = f"?{query}" if query else ""
        for said in [core.as_text(route), shown + q, *(m + q for m, s in aliases.items() if s == shown)]:
            if said not in routes:
                routes.append(said)
        return ids, routes

    for c in plan_file.entries(plan, "cases"):
        page(c.get("route"))[0].add(workspace.flat(c.get("id")))
    for r in plan_file.targets(plan):
        page(r)
    briefs = [_mine(items, ids, routes) for ids, routes in pages.values()] or [items]
    total = max(len(_changes(plan, mine)) for mine in briefs)
    return max(0, total - MAY_CHANGE_LINES), sum(len(x) > workspace.LINE_CHARS for x in lines[:MAY_CHANGE_LINES])


def _may_change_items(plan: JsonObj) -> list[object]:
    """The plan's legacy `may_change` as a list: one text written alone is one item."""
    v = plan.get("may_change")
    return v if isinstance(v, list) else [] if v is None else [v]
