"""The impact map (GLOSSARY), decided once: for one plan, its cases (after a run) and its saved walk, each affected
location's covering cases on its route, its status and the plan's gaps (`read`). The one place that decides whether an
affected location is covered, whether a case runs on its route and what state the saved walk is in: the plan lint
(hooks/posttooluse.py), the dispatch gate (ops.dispatch), the brief's Impact focus, REPORT.md and the Jira comment read
the map and only word it; what it says of the plan is the plan lint's impact part, each finding a plan_file.LintItem
that marks the gate's refusals (`ImpactMap.lint`). The cases come in as an argument (before a run, the plan's own):
nothing here reads `results`."""

from __future__ import annotations

import re
from pathlib import Path

from . import core, md, plan_file, run_folder, saved_walk, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable
    from typing import Any

    from .contracts import JsonObj, LocationStatus, WalkState
    from .plan_file import LintItem


IMP_ID = re.compile(r"IMP-\d+")
SEVERAL = re.compile(r"\s(?:and|&)\s|\+")  # a component field that joins two: "Badge and dropdown"; a comma
# or slash is not one (an aside, an abbreviation, a widget and its store): on real plans those were mostly one component
# what a component's name may list without naming another: an aside in brackets, numbers ("sections 4-1, 7 and 8")
_ASIDE = re.compile(r"\([^()]*\)")
_NUMBERS = re.compile(r"\d[\w.-]*(?:\s*(?:,|/|\+|&|\band\b)?\s*\d[\w.-]*)+")
# discovery gaps (GLOSSARY): each plan.json place that lists spots the dependency trace could not follow or confirm, by
# its keys from the plan's top (or plan_file's reader of it), with the words its lines take. A new source is one more
# line here: REPORT.md's Could not confirm lists it and it caps Confidence, and the plan lint names a code-worded line of
# a keyed one (plan_lint.plain_words_warnings), with no other change.
GAP_SOURCES: dict[tuple[str, ...] | Callable[[object], list[object]], str] = {
    ("source_analysis", "inaccessible_areas"): "Not traced: {}",
    ("source_analysis", "uncertain_areas"): "Uncertain: {}",
    plan_file.corrections: "Memory corrected: {}",
}
# after a run, the first of these results a covering case has decides the location's status
_AFTER_RUN: tuple[tuple[str, LocationStatus], ...] = (("FAIL", "failed"), ("BLOCKED", "blocked"))
TRACED = {"impact_map": list, "source_analysis": dict}  # what a plan that traced its change writes
NOT_RUN = "The automatic dependency search was not run: nothing cross-checked the trace."


@core.record
class Location:
    """One affected location: the first impact_map entry of an IMP-<n> id, as the map decides it."""

    entry: JsonObj  # its impact_map entry, as plan.json gives it
    id: str  # its IMP-<n>
    route: str  # its route, normalized; '' for none: a case on any route covers it
    page: str  # its route with its query (core.keyed_route), what a page is compared by: a query-routed app's
    # /index.php?page=zones is not ?page=maps
    named: list[str]  # the case ids its covering_cases lists, in order
    cases: list[JsonObj]  # the named cases the plan has that run on its route, each once: the only ones that cover it
    unknown: list[str]  # the named ids the plan has no case for: they cover nothing
    off_route: list[str]  # the named ids whose case runs on another route: they cover nothing
    excluded: str  # its exclusion_reason on one line; '' for none
    status: LocationStatus  # before a run covered, excluded or uncovered; after one all but covered
    ac_matches: tuple[str, ...] = ()  # AC ids whose text names this entry's area or component
    named_acs: tuple[str, ...] = ()  # explicit AC ids in the entry plus ac_matches (for verdict notes)
    shared_code: bool = False  # exclusion_reason relies on a "shares the same code" inference


@core.record
class ImpactMap:
    """A plan's impact map: one Location per affected location, and what the plan leaves unaccounted."""

    ran: bool  # the statuses are a run's (cases were given), not the plan's
    locations: list[Location]  # one per affected location, in the plan's order
    ruled_out: list[JsonObj]  # source_analysis.ruled_out's entries with both a route (normalized) and a reason
    uncovered: list[Location]  # the uncovered locations of a plan with cases (an analysis has none yet)
    unaccounted: list[JsonObj]  # each route the saved walk reached that is no location's, AC's or ruled-out route
    walk: WalkState  # the saved walk's state: saved, missing or unreadable
    unchecked: bool  # a traced ticket plan whose run folder has no saved walk: nothing cross-checked the trace
    discovery_gaps: list[str]  # each open discovery gap, one plain line in the app's words
    # the plan lint's impact part, one finding each; the gate refuses on each uncovered location, unaccounted route,
    # unreadable walk and AC-named exclusion with no valid decision (`refuses`; none of an analysis)
    lint: list[LintItem]


def _sentence(text: str) -> str:
    return f"{text}." if text and text[-1] not in ".!?…:" else text


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' * (n != 1)}"


def several_components(component: str) -> bool:
    """The field joins two or more components: an aside in brackets and a list of numbers are one component's."""
    text = component
    while _ASIDE.search(text):
        text = _ASIDE.sub("", text)
    return bool(SEVERAL.search(_NUMBERS.sub("N", text)))


def _named(entry: JsonObj) -> list[str]:
    said = entry.get("covering_cases")
    return [str(c).strip() for c in said if str(c).strip()] if isinstance(said, list) else []


def _impact_ids(case: JsonObj) -> list[str]:
    said = case.get("impact_ids")  # as the brief's Impact focus reads them, each stripped
    return [s for i in said if (s := str(i).strip())] if isinstance(said, list) else []


def _on_route(route: object, case: JsonObj) -> bool:
    """Whether `case` runs on an entry's page (`route` as the entry writes it; none: any case): core.same_page, so a
    case on another query page of a query-routed app covers nothing (found by the code audit)."""
    return not core.norm_route(route) or core.same_page(route, case.get("route"))


def _ruled(x: object) -> bool:
    return isinstance(x, dict) and bool(core.norm_route(x.get("route"))) and bool(plan_file.text(x.get("reason")))


def _ruled_out_said(plan: JsonObj) -> object:
    sa = plan.get("source_analysis")
    return sa.get("ruled_out") if isinstance(sa, dict) else None


# ---------- each finding's one wording: the lint and the gate say it alike
def _item(text: str, refuses: bool = False, cases: tuple[str, ...] = ()) -> LintItem:
    return plan_file.LintItem(text, "impact", refuses=refuses, cases=cases)


def _short(v: object, n: int) -> str:
    return core.short(plan_file.text(v), n)


def _uncovered_said(x: Location) -> str:
    where = ", ".join(w for w in (_short(x.entry.get("area"), 60), x.route) if w) or "?"
    return f"{x.id} ({where}) has no case on its route and no exclusion_reason"


def _route_said(r: JsonObj) -> str:
    return (
        f"the consumer finder reached {r['route']} ({_short(r.get('component'), 60) or '?'}), which is neither an "
        "affected location nor in source_analysis.ruled_out: make it an affected location, or rule it out with a reason"
    )


def _unreadable_said() -> str:
    walk = f"{run_folder.DATA}/{run_folder.consumers('').name}"
    return f"the consumer finder's saved walk ({walk}) could not be read: run qa-mem consumers again with --save <run folder>"


# ---------- the map
def _status(cases: list[JsonObj], excluded: str, ran: bool) -> LocationStatus:
    if not cases:
        return "excluded" if excluded else "uncovered"
    if not ran:
        return "covered"
    said = [core.as_text(c.get("status")) for c in cases]
    for result, status in _AFTER_RUN:
        if result in said:
            return status
    return "verified" if all(s == "PASS" for s in said) else "not verified"


def _own_cases(plan: JsonObj) -> dict[str, JsonObj]:
    """The plan's cases by id, an id's first case (the one the merge keeps)."""
    return {workspace.flat(c.get("id")): c for c in reversed(plan_file.entries(plan, "cases"))}  # as the merge keys it


def _location(
    x: JsonObj, own: dict[str, JsonObj], by_id: dict[str, JsonObj], ran: bool, acs: list[JsonObj] | None = None
) -> Location:
    """Impact_map entry `x` (an IMP-<n> id) as a Location. Membership is the plan's (`own`): an id no plan case has
    covers nothing; a case's route and (after a run) its result are `by_id`'s."""
    route, named = core.norm_route(x.get("route")), _named(x)
    known = [i for i in dict.fromkeys(named) if i in own]
    on = [by_id[i] for i in known if _on_route(x.get("route"), by_id[i])]
    ex = plan_file.impact_exclusion(x)
    excluded = ex.reason
    ac_list = acs or []
    return Location(
        entry=x,
        id=str(x["id"]),
        route=route,
        page=core.keyed_route(x.get("route")),
        named=named,
        cases=on,
        unknown=[i for i in dict.fromkeys(named) if i not in own],
        off_route=[i for i in known if not _on_route(x.get("route"), by_id[i])],
        excluded=excluded,
        status=_status(on, excluded, ran),
        ac_matches=tuple(plan_file.impact_ac_text_matches(x, ac_list)),
        named_acs=tuple(plan_file.impact_named_acs(x, ac_list)),
        shared_code=bool(excluded and plan_file.is_shared_code_reason(excluded)),
    )


def _locations(plan: JsonObj, cases: list[JsonObj] | None, acs: list[JsonObj] | None = None) -> list[Location]:
    """One Location per IMP-<n> id, its first entry's; a case's route and result are the given case's, else the
    plan's."""
    own = _own_cases(plan)
    by_id = {**own, **{workspace.flat(c.get("id")): c for c in reversed(cases or [])}}
    out: dict[str, Location] = {}
    for x in plan_file.entries(plan, "impact_map"):
        iid = str(x.get("id") or "")
        if IMP_ID.fullmatch(iid) and iid not in out:
            out[iid] = _location(x, own, by_id, cases is not None, acs)
    return list(out.values())


def _ruled_out(plan: JsonObj) -> list[JsonObj]:
    """plan.json's `source_analysis.ruled_out` (references/planning.md): {route, reason}, the route normalized; an entry
    without both rules nothing out."""
    said = _ruled_out_said(plan)
    return [
        {"route": core.norm_route(x["route"]), "reason": plan_file.text(x["reason"])}
        for x in (said if isinstance(said, list) else [])
        if _ruled(x)
    ]


def _unaccounted(
    plan: JsonObj, locations: list[Location], ruled: list[JsonObj], routes: list[JsonObj]
) -> list[JsonObj]:
    """Each saved-walk route that is neither a location's route, an AC's route (the ticket's own page), an exploration's
    target page (found by audit: targets whose walks reach each other were each to be placed or ruled out) nor ruled
    out, and nor is any shell route it is shown at (`shown_at`: one page, the route a plan names): its first `routes`
    entry, the route normalized."""
    known = (
        {x.route for x in locations}
        | {
            core.norm_route(a.get("route"))
            for t in plan_file.entries(plan, "tickets")
            for a in plan_file.entries(t, "acs")
        }
        | {x["route"] for x in ruled}
        | {workspace.page_key(t) for t in plan_file.targets(plan)}
    )
    out = []
    for r in routes:
        route = core.norm_route(r["route"])
        if route and route not in known and not known & set(shown_at(r)):
            known.add(route)
            out.append({**r, "route": route})
    return out


def shown_at(route: JsonObj) -> list[str]:
    """The shell routes a saved-walk route entry says the app shows it at (`shown_at`), normalized; [] for none."""
    said = route.get("shown_at")
    return [r for r in (core.norm_route(x) for x in said if isinstance(x, str)) if r] if isinstance(said, list) else []


def _entry_warnings(plan: JsonObj, locations: list[Location]) -> list[LintItem]:
    """What is wrong with plan.json's impact_map: a bad or repeated id, a covering case the plan has no case for, one on
    another route than its entry's, a case's impact_ids and an entry's covering_cases that disagree, a `component` that
    joins several (one affected location each, GLOSSARY), and (not in an analysis) an uncovered location, which the
    gate refuses."""
    items = plan.get("impact_map")
    if items is None:
        return []
    if not isinstance(items, list):
        return [_item("`impact_map` must be a list of objects (references/planning.md)")]
    analysis = plan_file.kind(plan) == "analysis"
    own = _own_cases(plan)
    first = {x.id: x for x in locations}
    out: list[LintItem] = []
    seen: set[str] = set()
    for n, x in enumerate(items, 1):
        iid = str(x.get("id") or "") if isinstance(x, dict) else ""
        if not IMP_ID.fullmatch(iid):
            out.append(_item(f"impact_map entry {n} needs an id IMP-<n>"))
            continue
        if iid in seen:
            out.append(_item(f"impact_map repeats id {iid}"))
        seen.add(iid)
        loc = first[iid] if first[iid].entry is x else _location(x, own, own, False)  # a repeat: linted alike
        out += [_item(f"{iid} names {tc}, which no case has", cases=(tc,)) for tc in loc.unknown if not analysis]
        for tc in (tc for tc in dict.fromkeys(loc.named) if tc not in loc.unknown):
            if tc in loc.off_route:
                where = core.keyed_route(own[tc].get("route"))
                said = (
                    f"{iid} ({core.keyed_route(x.get('route')) or loc.route}) names {tc}, which "
                    + (f"runs on {where}" if where else "has no route")
                    + ": a case covers an affected location on its route only"
                )
                out.append(_item(said, cases=(tc,)))
            if iid not in _impact_ids(own[tc]):
                said = f"{iid} names {tc}, but {tc}'s impact_ids don't list {iid}: the two must agree"
                out.append(_item(said, cases=(tc,)))
        component = plan_file.text(x.get("component"))
        if several_components(component):
            said = (
                f"{iid}{f' ({loc.route})' if loc.route else ''} names several components ({component}): give each one "
                "that shows the change its own entry; one case may cover them all"
            )
            out.append(_item(said))
        if not analysis and loc is first[iid] and loc.status == "uncovered":
            out.append(_item(_uncovered_said(loc), refuses=True))
    for c in plan_file.entries(plan, "cases"):
        cid = workspace.flat(c.get("id"))  # flat: as _own_cases keys it
        mine = (cid,) if cid else ()
        for i in _impact_ids(c):
            if i not in seen:
                out.append(_item(f"{c.get('id')} names {i}, which impact_map does not list", cases=mine))
            elif cid not in first[i].named:
                said = f"{c.get('id')} names {i}, but {i}'s covering_cases don't list {c.get('id')}: the two must agree"
                out.append(_item(said, cases=mine))
    return out


def _ruled_out_warnings(plan: JsonObj) -> list[LintItem]:
    """A ruled_out list that isn't one, or an entry of it without a route and a reason."""
    said = _ruled_out_said(plan)
    if said is not None and not isinstance(said, list):
        return [
            _item(
                "`source_analysis.ruled_out` must be a list of objects with a route and a reason "
                "(references/planning.md)"
            )
        ]
    return [
        _item(f"source_analysis.ruled_out entry {n} needs a route and a reason")
        for n, x in enumerate(said or [], 1)
        if not _ruled(x)
    ]


def gap_texts(plan: JsonObj, path: tuple[str, ...] | Callable[[object], list[object]]) -> list[str]:
    """The texts one GAP_SOURCES source holds in `plan`, as the report and the plan lint both read them
    (plan_file.texts: an object as its `text`)."""
    node: Any = path(plan) if callable(path) else plan
    for key in () if callable(path) else path:
        node = node.get(key) if isinstance(node, dict) else None
    return plan_file.texts(node)


def _discovery_gaps(plan: JsonObj, walk: str, unresolved: list[str], unchecked: bool) -> list[str]:
    """Each open discovery gap, plain, one line each, unescaped: the plan's (GAP_SOURCES) as written, those its planner
    wrote in code terms counted instead; the spots the saved walk could not follow, counted; a saved walk that can't be
    read; a traced plan with no saved walk."""
    out, coded = [], 0
    for path, said in GAP_SOURCES.items():
        for x in gap_texts(plan, path):
            if md.code_names(x):
                coded += 1
            else:
                out.append(_sentence(said.format(x)))
    if coded:
        out.append(
            f"{_plural(coded, 'more place')} the dependency trace could not confirm, described in code terms only."
        )
    if unresolved:
        out.append(f"{_plural(len(unresolved), 'place')} in the code the automatic dependency search could not follow.")
    if walk == "unreadable":
        out.append("The automatic dependency search's result could not be read: nothing cross-checked the trace.")
    if unchecked:
        out.append(NOT_RUN)
    return out


def has_cases(plan: JsonObj) -> bool:
    """Whether a plan has test cases to gate: not an analysis (its cases come with the plan)."""
    return plan_file.kind(plan) != "analysis"


def _ac_exclusion_checks(plan: JsonObj, locations: list[Location], run_dir: str | Path | None) -> list[LintItem]:
    """Item 6 (ADR 0013): an excluded impact_map entry whose area/component is named in an AC's text needs
    `decided_by` (`user` or `rule`) and `ref`, else the gate refuses it; a 'shares the same code' inference warns only
    (verdict notes list it)."""
    if not has_cases(plan):
        return []
    rules = workspace.read_rules(core.project_of(run_dir)) if run_dir else ""
    open_qs = plan_file.open_question_nums(plan)
    out: list[LintItem] = []
    for loc in locations:
        if loc.status != "excluded" or not loc.ac_matches:
            continue
        ex = plan_file.impact_exclusion(loc.entry)
        where = ", ".join(w for w in (_short(loc.entry.get("area"), 60), loc.route) if w) or "?"
        acs_said = ", ".join(loc.ac_matches)
        if not ex.decided_by and loc.shared_code:
            said = (
                f"{loc.id} ({where}) excludes AC-named location ({acs_said}) by 'shares the same code' inference "
                f"({_short(ex.reason, 80)}): add a case or a user/rule decision, otherwise the verdict is capped at "
                "PASS WITH NOTES"
            )
            out.append(_item(said))
            continue
        if err := plan_file.exclusion_error(ex, rules, open_qs):
            out.append(_item(f"{loc.id} ({where}) is named in {acs_said} and its exclusion {err}", refuses=True))
    return out


def read(plan: JsonObj, cases: list[JsonObj] | None = None, run_dir: str | Path | None = None) -> ImpactMap:
    """The impact map of `plan`: before a run (`cases` None) from the plan's own cases; after one, `cases` are the
    merged cases with their results (a pass kept from an earlier build among them). `run_dir`, the run folder, holds the
    saved walk; without it no route is checked."""
    plan = plan if isinstance(plan, dict) else {}
    all_acs = [a for t in plan_file.tickets(plan) for a in plan_file.entries(t, "acs")]
    locations = _locations(plan, cases, all_acs)
    ruled = _ruled_out(plan)
    saved = saved_walk.read(run_dir, plan_file.targets(plan))
    walk, routes, unresolved = saved.state, saved.routes, saved.unresolved
    unaccounted = _unaccounted(plan, locations, ruled, routes)
    # a traced plan (an impact map or a source analysis: a black-box or --no-trace plan writes neither) with no saved
    # walk; its impact map left out is no excuse (found by audit: leaving it out hid the missing walk)
    traced = plan_file.kind(plan) != "explore" and any(isinstance(plan.get(k), t) for k, t in TRACED.items())
    tickets = plan_file.tickets(plan)
    unchecked = traced and bool(tickets) and run_dir is not None and walk == "missing"
    gated = has_cases(plan)  # an analysis has no cases yet: nothing of it is a gap
    uncovered = [x for x in locations if x.status == "uncovered"] if gated else []
    bad_walk = [_item(_unreadable_said(), refuses=gated)] if walk == "unreadable" else []
    return ImpactMap(
        ran=cases is not None,
        locations=locations,
        ruled_out=ruled,
        uncovered=uncovered,
        unaccounted=unaccounted,
        walk=walk,
        unchecked=unchecked,
        discovery_gaps=_discovery_gaps(plan, walk, unresolved, unchecked),
        lint=_entry_warnings(plan, locations)
        + _ac_exclusion_checks(plan, locations, run_dir)
        + _ruled_out_warnings(plan)
        + [_item(_route_said(r), refuses=gated) for r in unaccounted]
        + bad_walk,
    )
