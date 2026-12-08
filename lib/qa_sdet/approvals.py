"""Run approvals (ADR 0007), the one reader of plan.json's `approvals` and its legacy `may_change`: the needed
approvals planning recorded and the user's decision on each (`read`, an `ApprovalItem` each), and what they say for one
dispatch (`for_cases`, a `Scoped`): the gate's refusals (ADR 0013), the brief's MAY CHANGE, APPROVED SCOPE and DECLINED
APPROVALS lines. One rule scopes all four: an item covers a dispatch when it names one of its given cases, or names no
case and one of its routes (an exploration's write on its page), or names neither. Imports core and workspace only."""

from __future__ import annotations

import json
import re

from . import core, plan_file, run_folder, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable
    from pathlib import Path

    from .contracts import JsonObj


KINDS = ("data_change", "target_scope", "operational")  # a run approval's `kind` (references/planning.md)
STATUSES = ("pending", "approved", "declined")  # planning writes pending; the run, the user's decision
DECIDED = ("approved", "declined")  # the statuses the user's decision leaves: a declined item never refuses
WRITE_KINDS = ("data_change", "operational")  # the approved kinds the brief's MAY CHANGE block passes on
PLACEHOLDER_RE = re.compile(  # a target or parameter value nobody filled in (fullmatch)
    r"\s*(?:tbd|tbc|\?+|<[^>]*>|none|n/?a|unknown|unspecified|to\s+be\s+(?:confirmed|decided|determined)|fill\s+in)?\s*",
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

    refusals: list[str]  # the dispatch gate's (ADR 0013's fourth refusal), each a phrase it names
    may_change: list[str]  # the legacy `may_change` lines, then the approved data-change and operational items' lines
    scope: list[str]  # the approved target-scope items' lines: read only, never MAY CHANGE
    declined: list[str]  # the declined items' lines, each after the cases it blocks


def skeleton(reviewed: bool = False) -> JsonObj:
    """A new plan's approvals block: prep's plan skeleton (planning records needed approvals; the run decides), or a
    new exploration's (`reviewed`: nothing to decide until the run adds an item for a page)."""
    return {"approvals": {"reviewed": reviewed, "items": []}}


def reset_run_approvals(run: str | Path) -> bool:
    """A batch of pages ended (ADR 0007): plan.json's decisions go back to pending (`reviewed` false, each approved or
    declined item pending, its parameters, target, cases and routes kept), so the next run asks the user again. A new
    exploration's empty reviewed block, and a plan with no `approvals`, are left as they are. Whether it wrote."""
    f = run_folder.plan(run)
    with workspace.qa_out_lock(run_folder.require_dir(run, "approvals", need_data=False)):
        try:
            plan = json.loads(f.read_text(encoding="utf-8-sig"))  # raw: written back whole, never its scrubbed copy
        except (OSError, ValueError, RecursionError):
            return False
        block = plan.get("approvals") if isinstance(plan, dict) else None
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
        core.write(f, json.dumps(plan, indent=1, ensure_ascii=False) + "\n")
    return True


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


def for_cases(plan: JsonObj, given_ids: Iterable[str] | None, routes: Iterable[str] = ()) -> Scoped:
    """What the plan's run approvals say for a dispatch of the cases `given_ids` on the page `routes` names (None: the
    whole plan, as the plan lint and the handoff read it). An item covers the dispatch when it names one of those
    cases, or names no case and one of `routes`, or names neither; the legacy `may_change` lines name neither, so they
    reach every brief. Found by the fact check: an approval TC-2's dispatch would refuse reached TC-1's brief as MAY
    CHANGE, the gate and the brief scoping it two ways; found by audit: an exploration's write approval for one page
    reached every page of the batch, so an unapproved write on the others was never flagged."""
    a = read(plan)
    mine = _mine(a.items, None if given_ids is None else set(given_ids), list(routes))
    return Scoped(
        refusals=_refusals(a, mine),
        may_change=_changes(plan, mine)[:MAY_CHANGE_LINES],
        scope=list(dict.fromkeys(line(i) for i in mine if i.status == "approved" and i.kind == "target_scope")),
        declined=[  # led by its cases, else by an exploration's pages (found by audit: it named neither)
            (f"{', '.join(named)}: " if (named := i.cases or i.routes) else "") + line(i)
            for i in mine
            if i.status == "declined"
        ],
    )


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


def _refusals(a: PlanApprovals, mine: list[ApprovalItem]) -> list[str]:
    """ADR 0013's fourth refusal: no `approvals`, `approvals.reviewed` not true, or an item of the dispatch (`mine`)
    still undecided, or approved with no target, a placeholder target or a parameter left blank. A declined item never
    refuses: the brief passes it on and its cases block."""
    if not a.present:
        return [f"`approvals` is missing: the run asks the user about each needed approval and records it ({DOC})"]
    out = []
    if a.reviewed is not True:
        out.append(f"`approvals.reviewed` is not true: the run's approval review has not happened ({DOC})")
    for i in a.items:
        if i.bad_scope:
            name = f"{i.id} ({core.short(i.summary, 60) or i.kind or '?'})"
            fields = " and ".join(f"`{f}`" for f in i.bad_scope)
            out.append(f"{name} has malformed {fields}: give a list of strings so dispatch knows which pages it covers")
    for i in mine:
        name = f"{i.id} ({core.short(i.summary, 60) or i.kind or '?'})"
        if i.status not in DECIDED:
            out.append(f"{name} is {i.status or 'undecided'}: ask the user to approve or decline it")
        elif i.status == "approved" and not i.target:
            out.append(f"{name} is approved with no `target`: name what it acts on")
        elif i.status == "approved" and is_placeholder(i.target):
            out.append(
                f"{name} is approved with placeholder `target` ({core.short(i.target, 40)}): name what it acts on"
            )
        elif i.status == "approved" and i.missing_params:
            out.append(f"{name} is approved with no value for {', '.join(i.missing_params)}: ask the user for it")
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
