"""The plan lint and the dispatch gate (ADR 0013), one module: what the PostToolUse hook says when plan.json is
written (`write_warnings`), what `dispatch` refuses (`gate`), and which plans are gated (`is_gated`). Each refusal the
gate makes is a warning the lint gave at write (tests/test_plan_lint.py pins it). The report repeats only the impact
map's warnings and `unknown_acs`."""

from __future__ import annotations

from pathlib import Path

from . import core, impact_map, md, results, run_folder, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable

    from .contracts import JsonObj


def mode_of(plan: JsonObj) -> str:
    """The mode `dispatch` runs a plan in when not told: explore for an explore plan, else ticket."""
    return "explore" if plan.get("kind") == "explore" else "ticket"


def is_gated(plan: JsonObj, mode: str | None = None) -> bool:
    """Whether `dispatch` gates the plan's cases (in `mode`, else mode_of): a ticket run of a plan with cases (an
    analysis has none yet: impact_map.has_cases)."""
    return (mode or mode_of(plan)) == "ticket" and impact_map.has_cases(plan)


def refusals(plan: JsonObj, run_dir: str | Path | None, impact: impact_map.ImpactMap | None = None) -> list[str]:
    """What the gate refuses a gated plan for: each AC no case of its ticket covers, then the impact map's refusals
    (an uncovered affected location, a saved-walk route the plan leaves unaccounted, a saved walk that can't be
    read)."""
    impact = impact or impact_map.read(plan, None, run_dir)
    return uncovered_said(plan, results.merged_cases(plan, [], [])) + impact.refusals


def gate(plan: JsonObj, run: Path, mode: str) -> None:
    """The dispatch gate (ADR 0013), for `dispatch` in `mode`: BadInput for an analysis run as a ticket run (no cases
    yet), else naming each refusal that keeps a gated plan's cases from running. A plan made before the finder (no
    saved walk) is gated on its ACs and entries only, and told so."""
    if mode == "ticket" and not impact_map.has_cases(plan):
        raise core.BadInput("dispatch: plan.json has kind 'analysis' (no test cases yet); run /qa-sdet:qa-plan first")
    if not is_gated(plan, mode):
        return
    m = impact_map.read(plan, None, run)
    gaps = refusals(plan, run, m)
    if gaps:
        raise core.BadInput(
            f"dispatch: {run_folder.plan(run)} is not reconciled: give each gap a case, an exclusion_reason or a "
            "source_analysis.ruled_out entry (references/planning.md), then dispatch again:\n"
            + "\n".join(f"- {g}" for g in gaps)
            + (
                f"\nno saved consumer finder output ({run_folder.consumers(run).relative_to(run)}): its routes are not "
                "checked here, and "
                "REPORT.md lists the missing output as a discovery gap"
                if m.unchecked
                else ""
            )
        )


def write_warnings(doc: object, run_dir: str | Path) -> list[str]:
    """The plan lint: every warning the PostToolUse hook gives for a plan.json just written in run folder `run_dir`
    (`doc`, its parsed JSON), each a sentence: the merged cases' problems, a `may_change` the brief can't read or
    cuts, the impact map's warnings, the plan's shape, what the dispatch gate will refuse, a case naming an AC its
    ticket lacks, and code names in the words a report shows people."""
    warnings: list[str] = []
    cases = results.merged_cases(doc if isinstance(doc, dict) else {}, [], warnings)
    if not isinstance(doc, dict):
        return warnings
    if workspace.may_change(doc)[1]:  # an approval the tool can't read approves nothing
        warnings.append(
            "`may_change` must be a list of plain lines, one change the user approved each (no `none`, no "
            "number, no object): the brief says MAY CHANGE: nothing for what it can't read."
        )
    warnings += _may_change_cut(doc)
    impact = impact_map.read(doc, None, run_dir)
    warnings += [w + "." for w in impact.warnings]
    warnings += [w + "." for w in plan_shape_warnings(doc)]
    if is_gated(doc):
        warnings += [w + ": dispatch refuses the plan until it has one." for w in uncovered_said(doc, cases)]
    warnings += [w + "." for w in unknown_acs(results.plan_tickets(doc), cases)]
    warnings += [w + "." for w in plain_words_warnings(doc, impact)]
    return warnings


def _may_change_cut(plan: JsonObj) -> list[str]:
    """What of plan.json's `may_change` no brief passes on to the explorer, as warnings. Found by audit: lines past the
    limit never reached the brief's MAY CHANGE block, and the cases that needed them ended BLOCKED with no word why."""
    extra, long = workspace.may_change_cut(plan)
    n, chars = workspace.MAY_CHANGE_LINES, workspace.LINE_CHARS
    out = []
    if extra:
        out.append(
            f"`may_change` has {n + extra} lines: a brief passes on only the first {n}; the other {extra} are not passed "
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


def uncovered_said(plan: JsonObj, cases: list[JsonObj]) -> list[str]:
    """Each AC no case of its ticket covers, in the dispatch gate's words; the plan lint says them when plan.json is
    written."""
    said = lambda a: core.short(" ".join(core.as_text(a.get("text")).split()), 80) or "?"
    return [
        f"{t['key']} {results.ac_id(a)} ({said(a)}) has no case"
        for t in results.plan_tickets(plan)
        for a in results.uncovered_acs(t, [c for c in cases if c.get("ticket") == t["key"]])
    ]


def plan_shape_warnings(plan: JsonObj) -> list[str]:
    """The plan lint's warnings for what every check reads past: `tickets` or `cases` that is no list, a ticket with no
    text key (it gets no verdict), `acs` that is no list, an AC with no id or one its ticket repeats (none is checked
    as an AC)."""
    out = [f"`{k}` must be a list of objects (references/planning.md)" for k in ("tickets", "cases")
           if k in plan and not isinstance(plan[k], list)]  # fmt: skip
    tickets = plan.get("tickets")
    for n, t in enumerate(tickets if isinstance(tickets, list) else [], 1):
        key = t.get("key") if isinstance(t, dict) else None
        name = key if isinstance(key, str) and key else f"ticket {n}"
        if name != key:
            out.append(f"{name} needs a text `key`: without one it gets no verdict and its ACs are not checked")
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
    return out


def unknown_acs(tickets: Iterable[JsonObj], cases: Iterable[JsonObj]) -> list[str]:
    """A warning for each AC a case (merged_cases', its ticket resolved) names that its ticket doesn't list: that
    case covers nothing. A ticket listing no AC is not checked."""
    out, cases = [], list(cases)
    for t in tickets:
        have = {results.ac_key(results.ac_id(a)) for a in results.entries(t, "acs") if results.ac_id(a)}
        for c in (c for c in cases if have and c.get("ticket") == t["key"]):
            out += [
                f"{c['id']} names {a}, which {t['key']} doesn't have: fix the case's `ac` in plan.json"
                for a in sorted(results.case_acs(c) - have)
            ]
    return out


def plain_words_warnings(plan: JsonObj, impact: impact_map.ImpactMap) -> list[str]:
    """The plan lint's words check, warnings only: the fields a report shows people (each ticket's `overview`, each
    affected location's `area`, `component` and `expected`, each ruled-out route's `reason`, the trace's
    `inaccessible_areas` and `uncertain_areas`) holding a code name (md.code_names), and a ticket of an analysis, plan
    or ticket run with no overview; `impact` is the plan's impact map (impact_map.read). The technical fields
    (`relationship`, `files`, the rest of `source_analysis`) are the plan's own record, never read here. Kept out of the
    impact map's warnings, which the report's validation repeats into the handoff: the plan hook says these once, as
    the plan is written."""
    if not isinstance(plan, dict):
        return []
    rule = "write it in the app's own words (references/feature-trace.md, Plain-English output rules)"
    out = []
    for t in results.plan_tickets(plan):
        overview = core.as_text(t.get("overview")).strip()
        if not overview and plan.get("kind") in ("analysis", "plan", "ticket"):
            out.append(
                f"{t['key']} has no overview: write 2-4 plain sentences on what the ticket changes, why, and what a "
                "user sees after it (references/planning.md)"
            )
        if names := md.code_names(overview):
            out.append(f"{t['key']} overview names code ({', '.join(names)}): {rule}")
    for x in impact.locations:
        for field in ("area", "component", "expected"):
            if names := md.code_names(core.as_text(x.entry.get(field))):
                out.append(f"{x.id} {field} names code ({', '.join(names)}): {rule}")
    for r in impact.ruled_out:
        if names := md.code_names(r["reason"]):
            out.append(f"ruled-out {r['route']} reason names code ({', '.join(names)}): {rule}")
    sa = plan.get("source_analysis")
    sa = sa if isinstance(sa, dict) else {}
    for key in ("inaccessible_areas", "uncertain_areas"):
        v = sa.get(key)
        said = v if isinstance(v, list) else [v]  # one text or a list, as the report reads it
        for n, x in enumerate(said, 1):
            if isinstance(x, str) and (names := md.code_names(x)):
                out.append(
                    f"{key.replace('_areas', '').replace('_', ' ')} area {n} names code ({', '.join(names)}): {rule}"
                )
    return out
