"""What a run folder's files say: `.data/plan.json` and the run files merged into cases, bugs, questions and a
verdict per ticket."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import core, md, scrub, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Sequence
    from typing import Any

    from .contracts import JsonObj, Verdict


VERDICT_ICON = {
    "FAIL": "❌ FAIL",
    "BLOCKED": "⛔ BLOCKED",
    "PASS WITH NOTES": "⚠️ PASS WITH NOTES",
    "PASS": "✅ PASS",
    "NOT STARTED": "⏳ NOT STARTED",
}


def load_json(path, warnings):
    try:
        # not a vulnerability (S2083): callers pass fixed names inside the run folder; bug ids are validated BUG-n
        return scrub.redact_json(json.loads(Path(path).read_text(encoding="utf-8-sig")))  # NOSONAR
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as e:
        warnings.append(f"{Path(path).name} unreadable ({type(e).__name__})")
        return None


def mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def earlier_attempt(data, slug):
    """Whether run-<slug>.json is older than brief-<slug>.md: a route dispatched again (--resume, --retest, a re-run)
    keeps its earlier run file, so one its explorer didn't write since is the earlier attempt's, not this one's."""
    return mtime(data / f"run-{slug}.json") < mtime(data / f"brief-{slug}.md")


def given_cases(run_dir: str | Path, slug: str) -> list[str]:
    """The ids of the plan's cases on the route of brief-<slug>.md: each needs a status in run-<slug>.json before its
    explorer stops (audit.verify_run)."""

    route = workspace.brief_fields(run_dir, slug).get("route")
    plan = load_json(Path(run_dir) / ".data" / "plan.json", [])
    return [
        str(c["id"])
        for c in entries(plan, "cases")
        if c.get("id") not in (None, "") and route and core.route_key(c.get("route")) == core.route_key(route)
    ]


def load_run(run_dir: str | Path) -> dict[str, Any]:
    """{'plan': {...}, 'runs': [(file name, run dict)], 'warnings': [...], 'unread': [run file names that couldn't be
    read: verdict() blocks on them]}; missing pieces are simply absent."""
    data, warnings, unread = Path(run_dir) / ".data", [], []
    plan = load_json(data / "plan.json", warnings)
    if plan is not None and not isinstance(plan, dict):
        warnings.append("plan.json is not an object")
        plan = None
    runs = []
    for f in sorted(data.glob("run-*.json"), key=lambda x: (mtime(x), x.name)):
        if f.is_symlink() and not f.exists():
            warnings.append(f"{f.name} unreadable (FileNotFoundError)")
            unread.append(f.name)
            continue
        r = load_json(f, warnings)
        if not isinstance(r, dict):  # the file is there, its results are not
            unread.append(f.name)
        if isinstance(r, dict):
            runs.append((f.name, r))
            for key in ("cases", "bugs", "pages", "questions", "not_tested"):  # dropped below: say so, don't hide it
                if r.get(key) is not None and not isinstance(r[key], list):
                    warnings.append(
                        f"{f.name}: `{key}` should be a list (got {type(r[key]).__name__}); "
                        f"its entries are not in this report"
                    )
        elif r is not None:
            warnings.append(f"{f.name} is not an object")
    if plan is not None and plan.get("kind") in ("analysis", "plan") and (runs or unread):
        # qa-plan (an analysis too) writes the ticket's folder, qa-out/tickets/<KEY>-<slug>/, which may hold its earlier runs: they ran
        warnings.append(f"plan.json has kind `{plan['kind']}`, but this folder has test runs: read as a ticket run")
        plan = {**plan, "kind": "ticket"}
    return {"plan": plan or {}, "runs": runs, "warnings": warnings, "unread": unread}


def entries(obj, key):
    v = obj.get(key) if isinstance(obj, dict) else None
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def plan_tickets(plan):
    """The plan's tickets that can get a verdict: those with a text key."""
    return [t for t in entries(plan, "tickets") if isinstance(t.get("key"), str) and t["key"]]


def unread_plan_key(p: str | Path, d: dict[str, Any]) -> str:
    """The key of a ticket's own folder (qa-out/tickets/<KEY>-<slug>/ or <KEY>/, `d` its load_run) that ran but whose
    plan.json gives no ticket a verdict (it can't be read): that ticket's newest run is BLOCKED, and no older folder's
    verdict stands in for it."""
    ran_unread = (d["runs"] or d["unread"]) and not plan_tickets(d["plan"])
    return workspace.ticket_folder_key(Path(p).name) if ran_unread else ""


# Not tested items are grouped in this order. A plain string (older runs) goes under "other".
NOT_TESTED_CATEGORIES = [
    ("safety", "Safety rules (not done on purpose)"),
    ("out_of_scope", "Out of scope for this ticket"),
    ("not_reached", "Not reached (route or run ended)"),
    ("needs_setup", "Needs a fault, account or data this run lacks"),
    ("heuristic", "Heuristics not run"),
    ("other", "Other"),
]


def not_tested(obj):
    """[(category key, text)] for run['not_tested']: a string (category other) or {"category", "text"}."""
    out = []
    items = obj.get("not_tested") if isinstance(obj, dict) else None
    for x in items if isinstance(items, list) else []:  # a string is not a list of letters (load_run warns about it)
        if isinstance(x, dict):
            cat = x.get("category")  # a list or dict category can't be looked up in a dict (TypeError)
            cat = cat if isinstance(cat, str) and cat in dict(NOT_TESTED_CATEGORIES) else "other"
            out.append((cat, str(x.get("text") or "")))
        elif isinstance(x, (str, int, float)) and not isinstance(x, bool):  # JSON true is no text ("True")
            out.append(("other", str(x)))
    return [(c, t) for c, t in out if t]


def case_image_re(cid: str) -> re.Pattern[str]:
    """Matches `<cid>.png` or `<cid>-<slug>.png` (never matching TC-10.png for TC-1)."""
    return re.compile(rf"^{re.escape(cid)}(?:-[A-Za-z0-9][A-Za-z0-9._-]*)?\.png$")


def case_evidence_paths(run_dir: str | Path, c: JsonObj) -> list[str]:
    """Ordered deduplicated relative `evidence/<name>` paths of non-empty regular PNGs for case `c`: explicit
    `c['evidence']` entries first (confined to `<run-folder>/evidence/`), then disk discovery of `<cid>.png` and
    `<cid>-<slug>.png` (`<cid>.png` before `<cid>-*.png`)."""
    cid = str(c.get("id") or "").strip()
    ev_dir = Path(run_dir) / "evidence"
    if not ev_dir.is_dir() or ev_dir.is_symlink():
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add_name(name: str) -> None:
        if not name or name in (".", "..") or "/" in name or "\\" in name or not name.lower().endswith(".png"):
            return
        rel = f"evidence/{name}"
        if rel in seen:
            return
        p = ev_dir / name
        if p.is_file() and not p.is_symlink() and p.stat().st_size > 0:
            seen.add(rel)
            out.append(rel)

    explicit = c.get("evidence")
    if isinstance(explicit, list):
        for item in explicit:
            if isinstance(item, str) and item.strip():
                add_name(Path(item).name)
    if cid and re.fullmatch(r"[\w.-]{1,40}", cid):
        pat = case_image_re(cid)
        disk = [p.name for p in ev_dir.iterdir() if pat.fullmatch(p.name)]
        nat = lambda s: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", s)]
        disk.sort(key=lambda name: (0 if name == f"{cid}.png" else 1, nat(name)))
        for name in disk:
            add_name(name)
    return out


def bug_id(b):
    for f in ("draft_path", "evidence"):
        m = re.search(r"(BUG-\d+)\.\w+$", str(b.get(f) or ""))
        if m:
            return m.group(1)
    return ""


MERGE_RANK = ("NOT_RUN", "BLOCKED", "PASS", "QUESTION", "FAIL")  # weakest first: what a run actually saw beats a skip


def now_build(runs):
    """The build of the newest run (load_run's order) that read one, else None. A ticket's folder keeps every re-run's
    files: a run file from another known build holds results the new build's run has not repeated."""
    known = [b for _, r in runs if (b := core.norm_build(r.get("build"))) != core.UNKNOWN]
    return known[-1] if known else None


def older_build(build, now):
    """A known build that is not `now` (now_build's): an unknown one can't be compared."""
    return bool(now) and core.norm_build(build) not in (core.UNKNOWN, now)


def build_rank(runs):
    """{build: (lowest, highest)} for each known build: the higher the newer. A build some run file reports is as new as
    the newest run file on it (load_run's order) and the newest run's (now_build) is the newest. One only a file kept a
    result from (its own `build`, from an earlier attempt of its page) is older than that file and can't be ordered
    against the other files' builds: it counts as the oldest when it is a pass's and just before its file when it is a
    skip's, so a skip never loses to a pass it may be newer than. An unknown build has no rank."""
    own, kept = {}, {}
    for n, (_, r) in enumerate(runs):
        if (b := core.norm_build(r.get("build"))) != core.UNKNOWN:
            own[b] = n
        for c in entries(r, "cases"):
            if isinstance(c.get("build"), str) and (b := core.norm_build(c["build"])) != core.UNKNOWN:
                kept[b] = n - 0.5
    rank = {b: (-1, at) for b, at in kept.items()} | {b: (n, n) for b, n in own.items()}
    if now := now_build(runs):
        rank[now] = (len(runs), len(runs))
    return rank


IMP_ID = re.compile(r"IMP-\d+")
SEVERAL = re.compile(r"\s(?:and|&)\s|[,/+]")  # a component field that joins two: "Badge and dropdown"
# what a component's name may list without naming another: an aside in brackets, numbers ("sections 4-1, 7 and 8")
_ASIDE = re.compile(r"\([^()]*\)")
_NUMBERS = re.compile(r"\d[\w.-]*(?:\s*(?:,|/|\+|&|\band\b)?\s*\d[\w.-]*)+")


def several_components(component: str) -> bool:
    """The field joins two or more components: an aside in brackets and a list of numbers are one component's."""
    text = component
    while _ASIDE.search(text):
        text = _ASIDE.sub("", text)
    return bool(SEVERAL.search(_NUMBERS.sub("N", text)))


def impact_items(plan: JsonObj) -> list[JsonObj]:
    """plan.json's impact_map entries with an IMP-<n> id (references/planning.md), first of each id, in order."""
    items = plan.get("impact_map") if isinstance(plan, dict) else None
    out: dict[str, JsonObj] = {}
    for x in items if isinstance(items, list) else []:
        if isinstance(x, dict) and IMP_ID.fullmatch(str(x.get("id") or "")):
            out.setdefault(str(x["id"]), x)
    return list(out.values())


def covering_cases(item: JsonObj) -> list[str]:
    said = item.get("covering_cases")
    return [str(c).strip() for c in said if str(c).strip()] if isinstance(said, list) else []


def _impact_ids(case: JsonObj) -> list[str]:
    said = case.get("impact_ids")
    return [str(i) for i in said] if isinstance(said, list) else []  # as the brief's Impact focus reads them


def on_route(item: JsonObj, case: JsonObj) -> bool:
    """Whether `case` runs on impact_map entry `item`'s route: only such a case covers it. An entry with no route (an
    older plan's, or one no browser reaches) takes a case on any route."""
    route = core.norm_route(item.get("route"))
    return not route or core.norm_route(case.get("route")) == route


def _off_route(iid: str, item: JsonObj, cid: str, case: JsonObj) -> list[str]:
    """The lint's word on covering case `cid` when it runs on another route than entry `iid`'s."""
    if on_route(item, case):
        return []
    where = core.norm_route(case.get("route"))
    return [
        f"{iid} ({core.norm_route(item.get('route'))}) names {cid}, which "
        + (f"runs on {where}" if where else "has no route")
        + ": a case covers an affected location on its route only"
    ]


def impact_warnings(plan: JsonObj, run_dir: str | Path | None = None) -> list[str]:
    """The plan lint: what is wrong with plan.json's impact_map (_impact_map_warnings), its ruled-out routes and, given
    its run folder, each route the consumer finder's saved walk reached that the plan doesn't account for
    (_ruled_out_warnings), then each case naming an AC its ticket doesn't list (unknown_acs)."""
    if not isinstance(plan, dict):
        return []
    return (
        _impact_map_warnings(plan)
        + _ruled_out_warnings(plan, run_dir)
        + unknown_acs(plan_tickets(plan), merged_cases(plan, [], []))
    )


def plain_words_warnings(plan: JsonObj) -> list[str]:
    """The plan lint's words check, warnings only: the fields a report shows people (each ticket's `overview`, each
    affected location's `area`, `component` and `expected`, each ruled-out route's `reason`, the trace's
    `inaccessible_areas` and `uncertain_areas`) holding a code name (md.code_names), and a ticket of an analysis, plan
    or ticket run with no overview. The technical fields (`relationship`, `files`, the rest of `source_analysis`) are
    the plan's own record, never read here. Kept out of impact_warnings, which the report's validation repeats into
    the handoff: the plan hook says these once, as the plan is written."""
    if not isinstance(plan, dict):
        return []
    rule = "write it in the app's own words (references/feature-trace.md, Plain-English output rules)"
    out = []
    for t in plan_tickets(plan):
        overview = core.as_text(t.get("overview")).strip()
        if not overview and plan.get("kind") in ("analysis", "plan", "ticket"):
            out.append(
                f"{t['key']} has no overview: write 2-4 plain sentences on what the ticket changes, why, and what a "
                "user sees after it (references/planning.md)"
            )
        if names := md.code_names(overview):
            out.append(f"{t['key']} overview names code ({', '.join(names)}): {rule}")
    for x in impact_items(plan):
        for field in ("area", "component", "expected"):
            if names := md.code_names(core.as_text(x.get(field))):
                out.append(f"{x['id']} {field} names code ({', '.join(names)}): {rule}")
    for x in ruled_out(plan):
        if names := md.code_names(x["reason"]):
            out.append(f"ruled-out {x['route']} reason names code ({', '.join(names)}): {rule}")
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


def plan_gaps(plan: JsonObj, run_dir: str | Path | None = None) -> list[str]:
    """The dispatch gate (ADR 0013): one line per gap that keeps a ticket plan's cases from running: an AC no case of
    its ticket covers (uncovered_acs), then an affected location with no case on its route and no exclusion_reason
    (uncovered_entries), then, given the run folder, a route the consumer finder's saved walk reached that the plan
    doesn't account for (unaccounted_routes; no saved walk, none). An analysis (no cases yet) has none."""
    if not isinstance(plan, dict) or plan.get("kind") == "analysis":
        return []
    cases = merged_cases(plan, [], [])
    said = lambda x, key, n: core.short(" ".join(core.as_text(x.get(key)).split()), n)
    return (
        [
            f"{t['key']} {ac_id(a)} ({said(a, 'text', 80) or '?'}) has no case"
            for t in plan_tickets(plan)
            for a in uncovered_acs(t, [c for c in cases if c.get("ticket") == t["key"]])
        ]
        + [
            f"{x['id']} ({', '.join(w for w in (said(x, 'area', 60), core.norm_route(x.get('route'))) if w) or '?'}) has "
            "no case on its route and no exclusion_reason"
            for x in uncovered_entries(plan)
        ]
        + [
            f"the consumer finder reached {r['route']} ({said(r, 'component', 60) or '?'}), which is neither an affected "
            "location nor in source_analysis.ruled_out"
            for r in unaccounted_routes(plan, run_dir)
        ]
    )


def finder_output_missing(plan: JsonObj, run_dir: str | Path | None) -> bool:
    """Whether a traced ticket plan (it has an impact_map: `--no-trace` writes none, nor does qa-explore) has no saved
    consumer finder output in its run folder: made before the finder existed, or without `qa-mem consumers --save`
    (ADR 0013). The report lists it as a discovery gap, and the dispatch gate has no finder route to check."""
    from . import consumers

    return (
        isinstance(plan, dict)
        and plan.get("kind") != "explore"
        and bool(plan_tickets(plan))
        and isinstance(plan.get("impact_map"), list)
        and run_dir is not None
        and not (Path(run_dir) / ".data" / consumers.FILE).is_file()
    )


def _ruled_out_said(plan: JsonObj) -> object:
    sa = plan.get("source_analysis")
    return sa.get("ruled_out") if isinstance(sa, dict) else None


def _ruled(x: object) -> bool:
    return isinstance(x, dict) and bool(core.norm_route(x.get("route"))) and bool(core.as_text(x.get("reason")).strip())


def ruled_out(plan: JsonObj) -> list[JsonObj]:
    """plan.json's `source_analysis.ruled_out` (references/planning.md): each finder route that is no affected location,
    {route, reason}, the route normalized; an entry without both rules nothing out."""
    said = _ruled_out_said(plan) if isinstance(plan, dict) else None
    return [
        {"route": core.norm_route(x["route"]), "reason": " ".join(core.as_text(x["reason"]).split())}
        for x in (said if isinstance(said, list) else [])
        if _ruled(x)
    ]


def _ruled_out_warnings(plan: JsonObj, run_dir: str | Path | None) -> list[str]:
    """A ruled_out list that isn't one, or an entry of it without a route and a reason; then (given the run folder) each
    route the saved walk reached (.data/consumers.json) that is neither an impact_map entry's route, an AC's route (the
    ticket's own page) nor ruled out, once with its first component. No saved walk: nothing more (ADR 0014)."""
    said, out = _ruled_out_said(plan), []
    if said is not None and not isinstance(said, list):
        out.append(
            "`source_analysis.ruled_out` must be a list of objects with a route and a reason (references/planning.md)"
        )
    elif said:
        out += [
            f"source_analysis.ruled_out entry {n} needs a route and a reason"
            for n, x in enumerate(said, 1)
            if not _ruled(x)
        ]
    return out + [
        f"the consumer finder reached {r['route']} ({core.as_text(r.get('component')) or '?'}), which is neither an "
        "impact_map entry's route nor in source_analysis.ruled_out: make it an affected location, or rule it out with "
        "a reason"
        for r in unaccounted_routes(plan, run_dir)
    ]


def unaccounted_routes(plan: JsonObj, run_dir: str | Path | None) -> list[JsonObj]:
    """Each route the consumer finder's saved walk (<run_dir>/.data/consumers.json) reached that is neither an
    impact_map entry's route, an AC's route (the ticket's own page) nor ruled out: its first `routes` entry, the route
    normalized. [] without a run folder or a saved walk (ADR 0014). The plan lint's and the dispatch gate's."""
    if run_dir is None:
        return []
    from . import consumers

    known = (
        {core.norm_route(x.get("route")) for x in impact_items(plan)}
        | {core.norm_route(a.get("route")) for t in plan_tickets(plan) for a in entries(t, "acs")}
        | {x["route"] for x in ruled_out(plan)}
    )
    out = []
    for r in consumers.saved_routes(run_dir):
        route = core.norm_route(r["route"])
        if route and route not in known:
            known.add(route)
            out.append({**r, "route": route})
    return out


def _plan_cases(plan: JsonObj) -> list[JsonObj]:
    return [c for c in plan.get("cases") or [] if isinstance(c, dict)] if isinstance(plan.get("cases"), list) else []


def uncovered_entries(plan: JsonObj) -> list[JsonObj]:
    """The impact_map entries no plan case covers (a covering case on the entry's route, on_route) and that give no
    exclusion_reason: the dispatch gate's (plan_gaps). A covering case no plan case has covers nothing here."""
    by_id = {str(c.get("id")): c for c in reversed(_plan_cases(plan))}  # an id's first case, the one merged_cases keeps
    return [
        x
        for x in impact_items(plan)
        if not core.as_text(x.get("exclusion_reason")).strip()
        and not any(tc in by_id and on_route(x, by_id[tc]) for tc in covering_cases(x))
    ]


def _impact_map_warnings(plan: JsonObj) -> list[str]:
    """What is wrong with plan.json's impact_map: a bad or repeated id, a covering case or a case's impact_ids entry
    that names nothing, a covering case on another route than its entry's, a case's impact_ids and an entry's
    covering_cases that disagree, a `component` that joins several (one affected location each, GLOSSARY), and (not in an analysis, which has no cases yet) an entry with neither covering cases
    nor an exclusion_reason. [] without an impact_map."""
    items = plan.get("impact_map")
    if items is None:
        return []
    if not isinstance(items, list):
        return ["`impact_map` must be a list of objects (references/planning.md)"]
    analysis = plan.get("kind") == "analysis"
    cases = _plan_cases(plan)
    by_id = {str(c.get("id")): c for c in reversed(cases)}  # an id's first case, the one merged_cases keeps
    case_ids = set(by_id)
    out, seen = [], set()
    for n, x in enumerate(items, 1):
        iid = str(x.get("id") or "") if isinstance(x, dict) else ""
        if not IMP_ID.fullmatch(iid):
            out.append(f"impact_map entry {n} needs an id IMP-<n>")
            continue
        if iid in seen:
            out.append(f"impact_map repeats id {iid}")
        seen.add(iid)
        out += [
            f"{iid} names {tc}, which no case has" for tc in covering_cases(x) if tc not in case_ids and not analysis
        ]
        for tc in (tc for tc in covering_cases(x) if tc in case_ids):
            out += _off_route(iid, x, tc, by_id[tc])
            if iid not in _impact_ids(by_id[tc]):
                out.append(f"{iid} names {tc}, but {tc}'s impact_ids don't list {iid}: the two must agree")
        component = core.as_text(x.get("component")).strip()
        if several_components(component):
            where = core.norm_route(x.get("route"))
            out.append(
                f"{iid}{f' ({where})' if where else ''} names several components ({component}): give each one that "
                "shows the change its own entry; one case may cover them all"
            )
        if not analysis and not covering_cases(x) and not core.as_text(x.get("exclusion_reason")).strip():
            out.append(f"{iid} ({core.as_text(x.get('area')) or '?'}) has no covering case and no exclusion_reason")
    named = {str(x["id"]): covering_cases(x) for x in impact_items(plan)}
    for c in cases:
        for i in _impact_ids(c):
            if i not in seen:
                out.append(f"{c.get('id')} names {i}, which impact_map does not list")
            elif str(c.get("id")) not in named[i]:
                out.append(
                    f"{c.get('id')} names {i}, but {i}'s covering_cases don't list {c.get('id')}: the two must agree"
                )
    return out


def merged_cases(
    plan: JsonObj, runs: Sequence[tuple[str, JsonObj]], warnings: list[str] | None = None
) -> list[JsonObj]:
    """Plan cases with their result from the run JSONs (missing -> NOT_RUN); cases only a run knows are appended.
    Each gets status, actual, notes, bug. When several runs report one case, the most decisive result wins (FAIL over
    QUESTION over PASS over BLOCKED over NOT_RUN; the newest run on a tie), so another route listing a case as
    "not run" never hides its FAIL; but a BLOCKED or NOT_RUN result on a newer build (build_rank) than each of the
    case's PASSes beats them: the case ran again since (a PASS from an unknown build can't be ordered). A plan
    ticket's PASS whose own `build` is not its run file's (carry_prior kept it from an earlier attempt), or whose run
    file is from another known build than the newest run's (a ticket's folder keeps every re-run's files: a page the
    new build's run never reached), gets that build and `prior`: prior_passed lists it as a pass not re-run here. A
    plan case with no id or a repeated one can't get a result: it is left out and named in `warnings`, and the case
    kept under that id gets `id_tickets` (every ticket using the id: verdict() blocks them)."""
    warnings = [] if warnings is None else warnings
    valid_id = lambda v: isinstance(v, (str, int, float)) and not isinstance(v, bool) and v != ""  # as core.txt
    rank = lambda c: MERGE_RANK.index(core.case_status(c.get("status")) or "NOT_RUN")
    order, passed, reported = build_rank(runs), MERGE_RANK.index("PASS"), {}
    # id -> [(result, its run file's build, its own build's (lowest, highest) rank: None when unknown)]
    for _, r in runs:
        for c in entries(r, "cases"):
            if valid_id(c.get("id")):
                built = order.get(core.norm_build(c["build"] if isinstance(c.get("build"), str) else r.get("build")))
                reported.setdefault(str(c["id"]), []).append((c, r.get("build"), built))
    results, run_build = {}, {}
    for cid, got in reported.items():
        # a BLOCKED or NOT_RUN result on a newer build than each of its passes: it ran again since. A pass from an
        # unknown build can't be ordered: the most decisive result, as before
        passes = [n for c, _, n in got if rank(c) == passed]
        skips = [n[1] for c, _, n in got if rank(c) < passed and n is not None]
        known = [n[0] for n in passes if n is not None]
        since = bool(known) and len(known) == len(passes) and max(skips, default=-2) > max(known)
        for c, rb, _ in got:
            if since and rank(c) == passed:
                continue
            if cid not in results or rank(c) >= rank(results[cid]):
                results[cid], run_build[cid] = c, rb
    now = now_build(runs)
    out, seen = [], set()
    plan_cases = entries(plan, "cases")
    plan_ids = {str(p["id"]) for p in plan_cases if valid_id(p.get("id"))}
    keys = [t["key"] for t in plan_tickets(plan)]
    canon = {k.strip().upper(): k for k in keys}
    repeated = {}  # id -> the tickets of every plan case under it: which one a result belongs to can't be told
    for n, c in enumerate(plan_cases + [c for c in results.values() if str(c["id"]) not in plan_ids]):
        cid = str(c["id"]) if valid_id(c.get("id")) else ""  # a numeric id 0 is still an id; bool/list is not
        tk = c.get("ticket")  # its plan ticket, however the key is written; every verdict matches on the exact key
        if isinstance(tk, str) and tk.strip():
            tk = canon.get(tk.strip().upper(), tk)
        elif n < len(plan_cases) and len(keys) == 1 and not str(tk or "").strip():
            tk = keys[0]  # a one-ticket plan: a case naming no ticket is that ticket's (an explorer's own case isn't)
        if not cid or cid in seen:
            what = md.one_line(core.short(c.get("title") or c.get("expected") or "untitled", 60))
            warnings.append(
                f"plan.json: case '{what}' "
                + (f"repeats id {cid}" if cid else "has no id")
                + "; it is left out of this report: give it an id of its own (e.g. TC-99)"
            )
            if cid:  # a ticket that isn't text (a list) is no plan ticket's: None, so the set can hold it
                repeated.setdefault(cid, set()).add(tk if isinstance(tk, str) else None)
            continue
        seen.add(cid)
        res = results.get(cid, {})
        ac = c.get("ac")  # a case may cover several AC: "AC-1, AC-2" or a list
        ac = (
            ", ".join(str(a) for a in ac if isinstance(a, (str, int)) and not isinstance(a, bool))
            if isinstance(ac, list)
            else ac
        )
        merged = {
            **c,
            "id": cid,
            "ac": ac,
            "ticket": tk,
            "status": core.case_status(res.get("status")) or "NOT_RUN",
            "actual": core.as_text(res.get("actual")),
            "notes": core.as_text(res.get("notes")),
            "bug": core.as_text(res.get("bug")),
        }
        if "annotated" in res:
            merged["annotated"] = res["annotated"]
        if isinstance(res.get("evidence_annotated"), dict):
            ev_ann = {k: v for k, v in res["evidence_annotated"].items() if isinstance(k, str) and isinstance(v, bool)}
            if ev_ann:
                merged["evidence_annotated"] = ev_ann
        if isinstance(res.get("evidence"), list):
            merged["evidence"] = [str(x) for x in res["evidence"] if isinstance(x, str) and x.strip()]
        if isinstance(res.get("evidence_error"), str) and res["evidence_error"].strip():
            merged["evidence_error"] = res["evidence_error"].strip()
        ran_on = core.norm_build(res["build"] if isinstance(res.get("build"), str) else run_build.get(cid))
        if (
            tk in keys
            and merged["status"] == "PASS"
            and (res.get("prior") is True or ran_on != core.norm_build(run_build.get(cid)) or older_build(ran_on, now))
        ):
            merged.update(build=ran_on, prior=True)
        elif isinstance(res.get("build"), str) and ran_on != core.norm_build(run_build.get(cid)):
            merged.update(build=ran_on, kept=True)  # a FAIL or a question the new build's run never reached
        out.append(merged)
    for m in out:
        if m["id"] in repeated:
            m["id_tickets"] = repeated[m["id"]] | {m["ticket"] if isinstance(m["ticket"], str) else None}
    return out


def run_bugs(runs: Sequence[tuple[str, JsonObj]], warnings: list[str] | None = None) -> list[JsonObj]:
    """Every bug of every run, once, with id (BUG-n from its draft) and route. Two different bugs under one BUG-n
    (two explorers numbered alike) are both kept and named in `warnings`. A re-sighting by hash with no draft of a bug
    drafted here, or of one an earlier run file re-sighted by that hash, is that bug: its pages go in the first one's
    `seen_on` (ticket_bugs reads them)."""
    out, seen = [], {}
    for name, r in runs:
        route = core.norm_route(r.get("target")) if str(r.get("target") or "").startswith(("/", "http", "#")) else ""
        for b in entries(r, "bugs"):
            b = {**b, "id": bug_id(b), "route": core.norm_route(b.get("route")) or route, "target": route}
            # the run that saw it; a bug carried from an earlier attempt keeps that attempt's
            if not b.get("run_id") and isinstance(r.get("run_id"), str):
                b["run_id"] = r["run_id"]
            key = b["id"] or (b["route"], core.norm(b.get("title")))
            first = seen.get(key)
            if first is None:
                seen[key] = b
                out.append(b)
            elif b["id"] and (first["route"], core.norm(first.get("title"))) != (b["route"], core.norm(b.get("title"))):
                out.append(b)
                if warnings is not None:
                    warnings.append(
                        f"{name}: {b['id']} is also the id of another bug ({core.short(first.get('title'), 50)}); "
                        f"one draft file can't hold both: both are listed, check bugs/{b['id']}.md"
                    )
    # a re-sighting by hash (no draft) of a bug drafted in this folder is that bug, seen on one more page
    drafted, kept = [(stored_hash(b), b) for b in out if b["id"]], []
    for b in out:
        given = "" if b["id"] else core.given_hash(b.get("hash"))
        twin = next((d for h, d in drafted if h.startswith(given)), None) if given else None
        if twin is None:
            kept.append(b)
            drafted += [(given, b)] if given else []  # a known bug another page re-sights too is this one
        else:
            twin.setdefault("seen_on", []).extend((b["route"], b["target"]))
            twin.setdefault("hash", stored_hash(twin))  # a case may call it by that hash (bug_refs)
            # seen again is a reproduction rated like a new bug (run-json.md): what it adds is the drafted one's
            if tags := sorted(bug_tags(b) - bug_tags(twin) - {"NONE"}):
                twin["ticket"] = ", ".join(sorted(bug_tags(twin) - {"NONE"}) + tags)
            if first_word(b.get("classification")) == "confirmed":
                twin["classification"] = b["classification"]
            rank = lambda x: SEVERITY_RANK.get(first_word(x.get("severity")), -1)
            if rank(b) > rank(twin):
                twin["severity"] = b["severity"]
    return kept


SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}


def case_bugs(c):
    """Bugs a case names in `bug`: BUG-n ids and known bugs' 12-char hashes ("BUG-2", "BUG-2, 3f9a…", "see BUG-2")."""
    t = str(c.get("bug") or "")
    return set(re.findall(r"BUG-\d+", t)) | {h.lower() for h in re.findall(r"\b[0-9a-fA-F]{12}\b", t)}


def names_bug(text):
    """Whether a case's `bug` names one: BUG-n, a known bug's hash or a Jira key; `n/a`, `none` and `TBD` name none."""
    return bool(case_bugs({"bug": text}) or re.search(r"\b[A-Za-z][A-Za-z0-9]*-\d+\b", str(text or "")))


def bug_refs(b):
    """What a case may call this bug by: its BUG-n id and, for a known bug, its hash."""
    m = re.match(r"#?\s*([0-9a-fA-F]{4,})\b", str(b.get("hash") or "").strip())
    h = m.group(1)[:12].lower() if m else ""
    return {x for x in (str(b.get("id") or ""), h) if x}


def bug_tags(b):
    """The ticket keys a bug's `ticket` names, upper-cased: one key, or several ("S-1, S-2", a list)."""
    t = b.get("ticket")
    words = t if isinstance(t, (list, tuple)) else re.split(r"[\s,;/|&+]+", str(t or ""))
    return {str(w).strip().upper() for w in words if str(w).strip()}


def ticket_bugs(key, cases, bugs, known=()):
    """Bugs that belong to one ticket: tagged with it, referenced by one of its cases, or untagged on one of its routes
    (unless a case of another ticket names it: then it is that ticket's bug, not every ticket's on a shared page)."""
    mine = [c for c in cases if c.get("ticket") == key]
    refs = set().union(*map(case_bugs, mine))
    named = set().union(*(case_bugs(c) for c in cases if c.get("ticket") and c.get("ticket") != key))
    routes = {core.norm_route(c.get("route")) for c in mine if c.get("route")}
    tickets = {str(c.get("ticket")).strip().upper() for c in cases if c.get("ticket")} | {
        str(k).strip().upper() for k in known
    }
    # 's-1 ' is S-1, 'S-1, S-2' is both; 'none' or an unknown key is no tag
    # untagged: on one of the ticket's routes, or found by the run of one (a record page opened from its list page)
    return [
        b
        for b in bugs
        if str(key).strip().upper() in bug_tags(b)
        or (bug_refs(b) & refs)
        or (
            not (bug_tags(b) & tickets)
            and {b.get("route"), b.get("target"), *b.get("seen_on", ())} & routes
            and not (bug_refs(b) & named)
        )
    ]


def own_bugs(key, cases, its_bugs):
    """Those of a ticket's bugs (ticket_bugs) that are its own defects: tagged with it or named by one of its cases.
    The others were found on its page: a team fails a ticket for its own defects only (stated by one)."""
    refs = set().union(*(case_bugs(c) for c in cases if c.get("ticket") == key))
    return [b for b in its_bugs if str(key).strip().upper() in bug_tags(b) or bug_refs(b) & refs]


def bug_owners(bugs, cases, tickets):
    """Per bug, the plan tickets it counts for (as their verdicts count it), else the ticket it names (not 'none').
    One ticket_bugs pass per ticket: each pass reads every case."""
    owned = [(str(t), {id(x) for x in ticket_bugs(t, cases, bugs, tickets)}) for t in tickets]
    return [
        [t for t, ids in owned if id(b) in ids]
        or ([str(b["ticket"])] if b.get("ticket") and str(b["ticket"]).strip().lower() != "none" else [])
        for b in bugs
    ]


def first_word(v):
    """'confirmed' from 'Confirmed (2/2)', 'high' from 'High ': agents add words to the value."""
    return (core.norm(v).split() or [""])[0]


def is_serious(b):
    return first_word(b.get("classification")) == "confirmed" and first_word(b.get("severity")) in (
        "critical",
        "high",
    )


def _bug_word(b):
    sev = " ".join(str(b.get("severity") or "").split()).upper() or "unrated"
    extra = "" if first_word(b.get("classification")) in ("confirmed", "") else f" {str(b['classification']).lower()}"
    name = b.get("id") or ("known bug " if b.get("hash") else "") + " ".join(core.as_text(b.get("title")).split())
    return f"{name} {sev}{extra}"


def _some(parts, n=3):
    return "; ".join(parts[:n]) + (f"; +{len(parts) - n} more" if len(parts) > n else "")


def ac_id(ac):
    """An AC's id as text ('' when missing or not a string or number: a list there must not break the report)."""
    return str(ac["id"]).strip() if isinstance(ac.get("id"), (str, int)) and not isinstance(ac["id"], bool) else ""


def ac_key(a):
    """An AC id as compared: case and spaces don't count ('ac-1 ' is AC-1)."""
    return re.sub(r"\s+", "", str(a)).upper()


def case_acs(c):
    """The AC ids a case covers, as ac_key gives them: "AC-1", "AC-1, AC-2" or a list of them."""
    ac = c.get("ac")
    ids = ac if isinstance(ac, list) else re.split(r"[,;]", str(ac or ""))
    return {ac_key(a) for a in ids if isinstance(a, (str, int)) and not isinstance(a, bool) and str(a).strip()}


def unknown_acs(tickets: Iterable[JsonObj], cases: Iterable[JsonObj]) -> list[str]:
    """A warning for each AC a case (merged_cases', its ticket resolved) names that its ticket doesn't list: that
    case covers nothing. A ticket listing no AC is not checked."""
    out, cases = [], list(cases)
    for t in tickets:
        have = {ac_key(ac_id(a)) for a in entries(t, "acs") if ac_id(a)}
        for c in (c for c in cases if have and c.get("ticket") == t["key"]):
            out += [
                f"{c['id']} names {a}, which {t['key']} doesn't have: fix the case's `ac` in plan.json"
                for a in sorted(case_acs(c) - have)
            ]
    return out


def uncovered_acs(ticket: JsonObj, cases: Iterable[JsonObj]) -> list[JsonObj]:
    """`ticket`'s ACs with an id that none of `cases` (its own) covers: the report's uncovered ACs and the dispatch
    gate's (plan_gaps)."""
    covered = {a for c in cases for a in case_acs(c)}
    return [a for a in entries(ticket, "acs") if ac_id(a) and ac_key(ac_id(a)) not in covered]


def blocked_runs(cases, runs):
    """[(file name, run)] of the runs that ended BLOCKED on one of these cases' pages or reporting one of them: their
    PASS results can't be trusted. The one rule for verdict() and for what a partial --retest must re-run."""
    ids, routes = {c["id"] for c in cases}, {core.norm_route(c.get("route")) for c in cases if c.get("route")}
    return [
        (name, r)
        for name, r in runs
        if first_word(r.get("status")) == "blocked"
        and (core.norm_route(r.get("target")) in routes or any(str(x.get("id")) in ids for x in entries(r, "cases")))
    ]


def _failed_reason(fails):
    """One entry for the failed cases: the case and its AC, or how many failed and on which ACs; [] for none."""
    if len(fails) == 1:
        c = fails[0]
        failed = [f"{c['id']} failed" + (f" ({c['ac']})" if c.get("ac") else "")]
    else:  # several: one entry naming them all
        acs = sorted(
            {a for c in fails for a in case_acs(c)},
            key=lambda a: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", a)],
        )
        ids = [c["id"] for c in fails]
        failed = (
            [
                f"{len(ids)} cases failed ({', '.join(ids[:6])}{f', +{len(ids) - 6}' if len(ids) > 6 else ''})"
                + (f" on {', '.join(acs)}" if acs else "")
            ]
            if fails
            else []
        )
    return failed


LOST_WORD = {"FAIL": "failed", "BLOCKED": "blocked", "NOT_RUN": "not run", "QUESTION": "has an open question"}


def unowned(cases: list[JsonObj], known: Iterable[str]) -> list[JsonObj]:
    """The cases that did not pass and whose ticket is no plan ticket's ('S1', 'S-1, S-2'): no verdict counts them, so
    verdict() and the Jira comment name them."""
    plan_keys = {str(k).strip().upper() for k in known}
    return [
        c
        for c in cases
        if plan_keys
        and (c.get("status") or "NOT_RUN") != "PASS"
        and c.get("ticket")
        and not (isinstance(c["ticket"], str) and c["ticket"].strip().upper() in plan_keys)
    ]


@core.record
class Testing:
    """What the plan and the run files say beyond one ticket's own cases and bugs. verdicts() fills it once for every
    ticket; left out, the testing has started and has nothing more to say."""

    started: bool = True  # False while no test run has reported yet
    known: Iterable[str] = ()  # the plan's ticket keys: a bug or question tagged with another key is every ticket's
    runs: Sequence[tuple[str, JsonObj]] = ()  # [(file name, run)]: one that ended BLOCKED blocks what it tested
    prior_passed: Sequence[JsonObj] = ()  # cases from an earlier build not re-run in this partial retest
    questions: Sequence[JsonObj] = ()  # the plan's, as question_items gives them: an open [BLOCKING] one is a note
    unread: Sequence[str] = ()  # run files that couldn't be read (load_run): nothing passes while one is unknown


def blocked_reasons(key, cases: list[JsonObj], testing: Testing, jira: bool = False) -> list[str]:
    """Why ticket `key` is BLOCKED when no failure makes it FAIL, every reason ([] when nothing blocks it): its run
    files that couldn't be read, else no test case, else each case whose id repeats or that was blocked or not run, and
    each run that ended BLOCKED on its pages. verdict() gives REPORT.md the first two and counts the rest; `jira`: in
    the Jira comment's words, which name no file."""
    st = lambda c: c.get("status") or "NOT_RUN"
    mine = [c for c in cases if c.get("ticket") == key and not c.get("prior")]  # a prior pass is in prior_passed
    kept = [c for c in cases if c.get("ticket") == key and c.get("prior")]  # this folder's own, from an earlier build
    n = len(testing.unread)
    if n:
        return (
            [f"the results of {'one test run' if n == 1 else f'{n} test runs'} could not be read"]
            if jira
            else [f"{f} unreadable: its results are not counted" for f in testing.unread]
        )
    if not mine and not any(c.get("ticket") == key for c in testing.prior_passed):
        return ["no test cases"]
    # a reason names cases, never quotes what they saw: REPORT.md shows that once, in full, under the case's AC
    why = lambda c: (
        f": no result reported for {core.norm_route(c['route'])}"
        if st(c) == "NOT_RUN" and c.get("route") and not (c.get("notes") or c.get("actual"))
        else ""
    )
    unsure = [c for c in cases if key in c.get("id_tickets", ())]  # its result may be another plan case's
    stuck = {}  # same reason → one entry naming all its cases, so 12 blocked cases don't repeat one error 12 times
    plan = "the test plan" if jira else "plan.json"
    for c in unsure:
        stuck.setdefault(f"repeats an id in {plan}: its result can't be told apart", []).append(c["id"])
    for c in mine:
        if st(c) in ("BLOCKED", "NOT_RUN") and c not in unsure:
            stuck.setdefault(f"{'blocked' if st(c) == 'BLOCKED' else 'not run'}{why(c)}", []).append(c["id"])

    def ended(name, r):
        where = core.norm_route(r.get("target")) or ("" if jira else name)  # a run file's name is no Jira reader's
        said = " ".join(str(r["summary"]).split()) if r.get("summary") else ""
        return (f"the run on {where}" if where else "a run") + " ended BLOCKED" + (f": {said}" if said else "")

    return [
        (f"{ids[0]}" if len(ids) == 1 else f"{len(ids)} cases ({ids[0]}–{ids[-1]})") + f" {r}"
        for r, ids in stuck.items()
    ] + [ended(*x) for x in blocked_runs(mine + kept, testing.runs)]  # a kept pass does not hide its page's blocked run


def drift_of(ticket: str | JsonObj, jira: bool = False) -> str:
    """What the plan says changed in a ticket's requirements since its plan was made (its `drift`), on one line; ''
    when nothing did. verdict() makes it a PASS WITH NOTES reason; `jira`: in the Jira comment's words, which name no
    file."""
    d = ticket.get("drift") if isinstance(ticket, dict) else None
    if not d or isinstance(d, str):
        return " ".join(d.split()) if d else ""
    # drift that is not text (true, a list) still says the requirements changed, not which
    return "the ticket changed in Jira after its test plan was made" if jira else "see `drift` in plan.json"


def verdict(
    ticket: str | JsonObj, cases: list[JsonObj], bugs: list[JsonObj], testing: Testing | None = None
) -> tuple[Verdict, str]:
    """(verdict, reason) for one ticket: FAIL, BLOCKED, PASS WITH NOTES or PASS (rules: docs/GUIDE.md, "Reading REPORT.md");
    NOT STARTED while no test run has reported yet. An open [BLOCKING] question is the ticket's when it is tagged with
    it or with no plan ticket."""
    testing = testing or Testing()
    if not testing.started:
        return "NOT STARTED", "testing hasn't started yet"
    key = ticket.get("key") if isinstance(ticket, dict) else ticket
    mine = [c for c in cases if c.get("ticket") == key and not c.get("prior")]  # a prior pass is in prior_passed
    prior_mine = [c for c in testing.prior_passed if c.get("ticket") == key]
    its_bugs = ticket_bugs(key, cases, bugs, testing.known)
    st = lambda c: c.get("status") or "NOT_RUN"
    unsure = [c for c in cases if key in c.get("id_tickets", ())]  # its result may be another plan case's
    fails = [c for c in mine if st(c) == "FAIL" and c not in unsure]
    failed = _failed_reason(fails)
    own = own_bugs(key, cases, its_bugs)
    serious = [_bug_word(b) for b in own if is_serious(b)]
    if failed or serious:
        return "FAIL", _some(failed + serious)
    blocked = blocked_reasons(key, cases, testing)
    if blocked:
        return "BLOCKED", _some(blocked, 2)
    covered = {a for c in mine for a in case_acs(c)} | {a for c in prior_mine for a in case_acs(c)}
    qid = lambda q: re.match(r"\s*(Q\d+)\b", q["text"])
    drift = drift_of(ticket)
    acs = ticket.get("acs") if isinstance(ticket, dict) else None
    no_id = sum(not (isinstance(a, dict) and ac_id(a)) for a in (acs if isinstance(acs, list) else []))
    lost = unowned(cases, testing.known)
    blocking = open_blocking(key, testing)
    unnumbered = sum(not qid(q) for q in blocking)  # its text is in REPORT.md's What to do: counted here, not quoted
    notes = (
        ([f"requirements changed: {drift}"] if drift else [])
        + [f"{m.group(1)} open blocking question" for q in blocking if (m := qid(q))]
        + ([f"{unnumbered} open blocking question{'s' * (unnumbered != 1)}"] if unnumbered else [])
        + [f"{c['id']} open question" for c in mine if st(c) == "QUESTION"]
        + [
            _bug_word(b) + (" found on its page, not by its cases" if is_serious(b) and b not in own else "")
            for b in its_bugs
        ]
        + [
            f"{ac_id(a)} has no test case"
            for a in entries(ticket, "acs")
            if ac_id(a) and ac_key(ac_id(a)) not in covered
        ]
        + (
            [f"{no_id} AC{'s' * (no_id != 1)} with no id: no test case can cover {'it' if no_id == 1 else 'them'}"]
            if no_id
            else []
        )
        + [
            f"{c['id']} {LOST_WORD.get(st(c), 'not run')} and names no plan ticket: fix its `ticket` in plan.json"
            for c in lost
        ]
    )
    if prior_mine:
        pb = ", ".join(sorted({str(c.get("build") or core.UNKNOWN) for c in prior_mine}))
        notes.append(
            f"{len(prior_mine)} case{'s' * (len(prior_mine) != 1)} verified on prior build {pb}; not re-run here"
        )
    if notes:
        return "PASS WITH NOTES", _some(notes)
    return "PASS", f"all {len(mine)} cases passed"


def open_blocking(key, testing: Testing) -> list[JsonObj]:
    """The open [BLOCKING] plan questions of ticket `key`: tagged with it or with no plan ticket."""
    return [
        q
        for q in testing.questions
        if not q["resolved"] and "[BLOCKING]" in q["text"].upper() and question_of(q, key, testing.known)
    ]


@core.record
class TicketVerdict:
    """One ticket's results, decided once: REPORT.md, its Jira comment, the run index, history and the inbox's Last QA
    only print them (rules: docs/GUIDE.md, "Reading REPORT.md")."""

    v: Verdict  # FAIL, BLOCKED, PASS WITH NOTES, PASS, or NOT STARTED
    why: str  # the verdict's reason
    outcome: str  # REPORT.md's Outcome and the Jira comment's QA Status: Failed, Blocked, Inconclusive, ...
    disposition: str  # REPORT.md's Recommended Disposition: Reopen, Further Investigation, Retest, Close
    passed: int  # its cases that passed, the passes kept from an earlier build included
    total: int  # its cases, the passes kept from an earlier build included
    questions: list[JsonObj]  # its open [BLOCKING] plan questions
    blocked: list[str]  # why it is BLOCKED, every reason, in the Jira comment's words ([] for another verdict)
    bugs: list[JsonObj]  # its bugs, as its verdict counts them (a pass kept from an earlier build keeps its page's)
    prior: list[JsonObj]  # its passes kept from an earlier build, not re-run here (kept())


def kept(c: JsonObj) -> JsonObj:
    """A pass kept from an earlier build as the reports show it: a PASS, its id as text."""
    return {**c, "id": str(c.get("id") or "?"), "status": "PASS", "prior": True}


def ticket_verdict(ticket: JsonObj, cases: list[JsonObj], bugs: list[JsonObj], testing: Testing) -> TicketVerdict:
    """One ticket's TicketVerdict: verdict() and what follows from it. PASS WITH NOTES is Inconclusive while a question
    is open, else Partially Passed; BLOCKED needs investigation when nothing about it is known (no cases, unreadable
    run files), else a retest."""
    key = ticket["key"]
    v, why = verdict(ticket, cases, bugs, testing)
    mine = [c for c in cases if c.get("ticket") == key and not c.get("prior")]  # a prior pass is in prior_passed
    prior = [c for c in testing.prior_passed if c.get("ticket") == key]
    questions = open_blocking(key, testing)
    its_bugs = ticket_bugs(key, cases, bugs, testing.known)
    if v == "PASS WITH NOTES" and (questions or any(c.get("status") == "QUESTION" for c in mine)):
        outcome, disposition = "Inconclusive", "Further Investigation"
    elif v == "PASS WITH NOTES":
        fresh = [c for c in cases if not c.get("prior")]
        loose = its_bugs or unowned(fresh, testing.known)
        outcome, disposition = "Partially Passed", "Further Investigation" if loose else "Retest"
    elif v == "BLOCKED":
        unknown = testing.unread or not (mine or prior)  # blocked_reasons' first two reasons
        outcome, disposition = "Blocked", "Further Investigation" if unknown else "Retest"
    else:
        outcome, disposition = {"PASS": ("Passed", "Close"), "FAIL": ("Failed", "Reopen")}.get(
            v, ("Inconclusive", "Further Investigation")
        )
    passed = sum(c.get("status") == "PASS" for c in mine) + len(prior)
    blocked = blocked_reasons(key, cases, testing, jira=True) if v == "BLOCKED" else []
    return TicketVerdict(
        v,
        why,
        outcome,
        disposition,
        passed,
        len(mine) + len(prior),
        questions,
        blocked,
        its_bugs,
        list(map(kept, prior)),
    )


def _verdicts(
    plan: JsonObj,
    runs: Sequence[tuple[str, JsonObj]],
    cases: list[JsonObj],
    bugs: list[JsonObj],
    unread: Sequence[str] = (),
) -> dict[str, TicketVerdict]:
    """{ticket key: TicketVerdict} for every plan ticket; no runs and nothing unread: every ticket NOT STARTED."""
    testing = testing_of(plan, runs, cases, unread)
    return {t["key"]: ticket_verdict(t, cases, bugs, testing) for t in plan_tickets(plan)}


@core.record
class FolderResults:
    """A run folder's results, worked out once from load_run's read of it: REPORT.md, the run index, history and the
    inbox's Last QA only print them, so they can't disagree."""

    kind: str  # the plan's kind, else the first run's mode, else explore
    cases: list[JsonObj]  # its cases, merged: a pass kept from an earlier build is marked `prior`
    prior: list[JsonObj]  # the passes kept from an earlier build, not re-run here (kept())
    bugs: list[JsonObj]  # its bugs, merged
    owners: list[list[str]]  # per bug, the tickets it counts for (bug_owners)
    warnings: list[str]  # load_run's, and what merging the run files found
    tickets: dict[str, TicketVerdict]  # every plan ticket's; NOT STARTED in an analysis or a plan, which ran nothing
    lost: str  # the key of a ticket folder whose plan.json can't be read: that ticket is BLOCKED (unread_plan_key)


def folder_results(run_dir: str | Path, d: dict[str, Any]) -> FolderResults:
    """The FolderResults of the run folder `run_dir`, `d` its load_run (not changed)."""
    plan, runs = d["plan"], d["runs"]
    kind = str(plan.get("kind") or (runs[0][1].get("mode") if runs else "") or "explore")
    warnings = list(d["warnings"])
    cases, bugs = merged_cases(plan, runs, warnings), run_bugs(runs, warnings)
    ran = kind not in ("analysis", "plan")
    tickets = _verdicts(plan, runs if ran else (), cases, bugs, d["unread"] if ran else ())
    return FolderResults(
        kind=kind,
        cases=cases,
        prior=list(map(kept, prior_passed(cases))),
        bugs=bugs,
        owners=bug_owners(bugs, cases, list(tickets)),
        warnings=warnings,
        tickets=tickets,
        lost=unread_plan_key(run_dir, d),
    )


def testing_of(
    plan: JsonObj, runs: Sequence[tuple[str, JsonObj]], cases: list[JsonObj], unread: Sequence[str] = ()
) -> Testing:
    """What verdicts() tells verdict() of the plan and the run files beyond one ticket's cases and bugs (Testing)."""
    keys = [t["key"] for t in plan_tickets(plan)]
    return Testing(
        started=bool(runs or unread),
        known=keys,
        runs=runs,
        prior_passed=prior_passed(cases),  # verdict() takes each ticket's own from them
        questions=question_items(plan, "test plan"),
        unread=unread,
    )


def prior_passed(cases):
    """The merged `cases` marked `prior`: passes carry_prior kept from an earlier build in this folder, not re-run
    here."""
    return [c for c in cases if c.get("prior")]


def stored_hash(b):
    """The hash memory keeps the bug under: a re-sighting (a regression's draft) the hash it names, else one from its
    route and symptom (as ingest: a blank symptom falls back to the title)."""
    return core.given_hash(b.get("hash")) or core.bug_hash(
        core.norm_route(b.get("route")),
        core.cap(scrub.redact(core.as_text(b.get("symptom")))) or core.cap(scrub.redact(core.as_text(b.get("title")))),
    )


def carry_prior(run_dir: str | Path, slug: str, keep: bool = False) -> None:
    """Merge .data/prior-<slug>.json (the earlier run file, the date it was written and the case ids given since, saved
    by dispatch) into run-<slug>.json: an explorer dispatched again writes only what it ran, and a rewrite must not lose
    what the earlier attempt found. A given case takes its new result unless that is NOT_RUN; any other case keeps its
    earlier result (even one the explorer copied), stamped with the `build` and `ran` it came from. Except a PASS of an
    attempt that ended BLOCKED, which is not trusted: a case given again and not run has what the new file says of it
    (NOT_RUN), or no result. And a PASS from another known build than the new file's gives way to its BLOCKED, or to
    the NOT_RUN of a case given again (one held back is not re-run here). A FAIL the new file reports for a case not
    given replaces any earlier result but a FAIL: a failure seen is never lost. An earlier bug the new file doesn't list (by
    BUG-n, else hash) stays when a case names it (one not given and run again, by its earlier entry), or when no case
    ever named it and the build is the same (a continuation): a bug whose cases ran again and no longer name it is not
    carried. Questions and `changes` are joined by text, and each earlier change keeps in
    `change_approvals` what its attempt's brief approved (dispatch saved it: `may_change` is asked anew at every run);
    everything else is the new file's. Idempotent and best effort:
    an unreadable run file is left as it is, with its copy. The copy is removed unless `keep` (the stop hook: a bounced
    explorer may write its file again)."""
    data = Path(run_dir) / ".data"
    pf, rf = data / f"prior-{slug}.json", data / f"run-{slug}.json"
    try:
        prior = json.loads(pf.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return
    except (OSError, ValueError, RecursionError):
        prior = None  # nothing in it can be merged
    old = prior.get("run") if isinstance(prior, dict) else None
    if isinstance(old, dict):
        try:
            new = json.loads(rf.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            new = old  # the run file is gone: the earlier one is put back
        except (OSError, ValueError, RecursionError):
            return  # the explorer's file can't be read: the stop check sends it back; the copy waits
        if not isinstance(new, dict):
            return
        out = dict(new)
        bare = lambda r: {k: v for k, v in r.items() if k != "change_approvals"}  # what an explorer writes
        untouched = bare(new) == bare(old)
        if not untouched:  # equal: the explorer wrote nothing, and the earlier file stands as it is
            ids = prior.get("given") if isinstance(prior.get("given"), list) else []
            given = {str(x) for x in ids if isinstance(x, (str, int))}
            stamp = {"build": core.norm_build(old.get("build"))}
            if isinstance(prior.get("ran"), str):
                stamp["ran"] = prior["ran"]
            news = {str(c.get("id")): c for c in entries(new, "cases")}
            olds = {str(c.get("id")): c for c in entries(old, "cases")}
            ran_again = lambda cid: cid in given and core.case_status(news[cid].get("status")) not in (None, "NOT_RUN")
            # an earlier PASS from another build gives way to this one's BLOCKED, or to a given case's NOT_RUN (one held
            # back is not re-run here); an unknown build can't be ordered
            built = lambda c: core.norm_build(c["build"] if isinstance(c.get("build"), str) else old.get("build"))
            skipped = lambda cid: (
                cid in news
                and core.case_status(news[cid].get("status"))
                in (("BLOCKED", "NOT_RUN") if cid in given else ("BLOCKED",))
                and core.case_status(olds[cid].get("status")) == "PASS"
            )
            outran = lambda cid: (
                skipped(cid)
                and core.UNKNOWN not in (built(olds[cid]), core.norm_build(new.get("build")))
                and built(olds[cid]) != core.norm_build(new.get("build"))
            )
            # both builds unknown: nothing says the case ran again, so its PASS stays, marked as not re-run here
            unordered = lambda cid: (
                skipped(cid) and built(olds[cid]) == core.norm_build(new.get("build")) == core.UNKNOWN
            )
            # a PASS of an attempt that ended BLOCKED is not trusted (dispatch gave its cases again): given again and
            # not run, the case has what the new file says of it, or no result
            # shortcut: a case held back by hand (--cases) keeps that PASS, drop it too once a skill holds one back
            redo = {
                cid
                for cid, c in olds.items()
                if first_word(old.get("status")) == "blocked"
                and cid in given
                and not (cid in news and ran_again(cid))
                and core.case_status(c.get("status")) == "PASS"
            }
            # a FAIL reported on a case not given replaces any earlier result but a FAIL (found in audit: the earlier
            # PASS stood, a false PASS); an earlier FAIL stays, with the build it ran on
            failed = lambda cid: (
                core.case_status(news[cid].get("status")) == "FAIL"
                and core.case_status(olds[cid].get("status")) != "FAIL"
            )
            cases = [
                news[cid]
                if cid in news and (ran_again(cid) or cid in redo or outran(cid) or failed(cid))
                else {**stamp, **c, **({"prior": True} if unordered(cid) else {})}
                for cid, c in olds.items()
                if cid in news or cid not in redo
            ]
            cases += [c for c in entries(new, "cases") if str(c.get("id")) not in olds]
            if olds:
                out["cases"] = cases
            # the earlier entry of a case not given and run again still names its bug, even one a newer build replaced
            unrun = [c for cid, c in olds.items() if not (cid in news and ran_again(cid))]
            hash_of = lambda b: bug_refs({"hash": b.get("hash")})
            listed = {bug_id(b) for b in entries(new, "bugs")} - {""}
            hashes = set().union(*map(hash_of, entries(new, "bugs")))
            named = lambda b, cs: any(case_bugs(c) & bug_refs({**b, "id": bug_id(b)}) for c in cs)
            same_build = core.norm_build(new.get("build")) == core.norm_build(old.get("build"))
            carried = [
                b
                for b in entries(old, "bugs")
                if bug_id(b) not in listed
                and not hash_of(b) & hashes
                and (named(b, [*cases, *unrun]) or (same_build and not named(b, olds.values())))
            ]
            # the explorer names an earlier bug it sees again by its memory hash, under the title the card gave it:
            # that entry and the carried draft are one bug
            title = lambda b: " ".join(core.as_text(b.get("title")).split())
            again = {title(b): b for b in entries(new, "bugs") if b.get("hash") and not bug_id(b)}
            same = {title(b) for b in carried if not b.get("hash")} & set(again)
            # a bug only carried (not seen again) keeps the run id that saw it: ingest counts no new sighting; one seen
            # again is this attempt's, even when an earlier carry gave it an older attempt's run id
            rid = {"run_id": old["run_id"]} if isinstance(old.get("run_id"), str) and old["run_id"] else {}
            seen_again = lambda b: {**{k: v for k, v in b.items() if k != "run_id"}, "hash": again[title(b)]["hash"]}
            carried = [seen_again(b) if title(b) in same else {**rid, **b} for b in carried]
            if carried:
                out["bugs"] = [b for b in entries(new, "bugs") if again.get(title(b)) is not b or title(b) not in same]
                out["bugs"] += carried
            text = lambda q: str(q.get("text") if isinstance(q, dict) else q)
            for key in ("questions", "changes"):  # a record the earlier attempt created is still in the app
                qs = lambda r: r[key] if isinstance(r.get(key), list) else []  # noqa: B023 - called in this pass
                asked = set(map(text, qs(new)))
                if more := [q for q in qs(old) if text(q) not in asked]:
                    out[key] = qs(new) + more
        # each earlier change keeps what its attempt was approved to change: the brief is asked anew at every run; also
        # when the explorer wrote nothing (found by audit: the copy went with the report, and the newest brief judged)
        under = lambda r: r["change_approvals"] if isinstance(r.get("change_approvals"), dict) else {}
        earlier = old["changes"] if isinstance(old.get("changes"), list) else []
        made = {str(q): under(old).get(str(q), prior.get("may_change")) for q in earlier}
        if made := {q: v for q, v in made.items() if isinstance(v, list)}:
            out["change_approvals"] = {**under(new), **made}
        if out != new or not rf.exists():
            was = rf.stat() if untouched and rf.exists() else None
            core.write(rf, json.dumps(out, indent=2, ensure_ascii=False) + "\n")
            if was:  # still the earlier attempt's file: earlier_attempt() reads its time
                os.utime(rf, ns=(was.st_atime_ns, was.st_mtime_ns))
    if not keep:
        pf.unlink(missing_ok=True)


LEAD_RANK = {"HIGH": 0, "MEDIUM": 1}


def leads(runs, skip=()):
    """Follow-up leads the explorers left (`leads` in their run files), one per route and target, HIGH first; routes in
    `skip` (already explored) left out."""
    seen, out = set(), []
    for _, r in runs:
        for lead in entries(r, "leads"):
            route = core.norm_route(lead.get("route"))
            key = (route, core.norm(lead.get("target")))
            if route and route not in skip and key not in seen:
                seen.add(key)
                out.append({**lead, "route": route, "priority": str(lead.get("priority") or "MEDIUM").strip().upper()})
    return sorted(out, key=lambda x: LEAD_RANK.get(x["priority"], 2))


def read_text(path):
    try:
        # not a vulnerability (S2083): callers pass fixed names inside the run folder; bug ids are validated BUG-n
        return Path(path).read_text(encoding="utf-8", errors="replace")  # NOSONAR
    except OSError:
        return ""


# ---------- questions: plan, runs and QUESTION cases, merged; a string is open, {"text","status","answer"} as written ----
def _said(x, key):
    """A question's optional text field on one line ('' when missing or not text)."""
    v = x.get(key)
    return " ".join(v.split()) if isinstance(v, str) else ""


def question_items(obj, label):
    """The questions of a plan or run file: text, resolved, answer, where it was asked, its ticket, and what the team
    works on meanwhile (`assumption`) and what the answer changed (`resolution_impact`), both optional."""
    out = []
    raw = obj.get("questions") if isinstance(obj, dict) else None
    raw = [raw] if isinstance(raw, str) and raw.strip() else raw  # one question written as text, not as a list
    for x in raw if isinstance(raw, list) else []:
        if isinstance(x, dict):
            text, status, ans, tk = (
                str(x.get("text") or ""),
                x.get("status"),
                str(x.get("answer") or ""),
                x.get("ticket"),
            )
            more = {"assumption": _said(x, "assumption"), "resolution_impact": _said(x, "resolution_impact")}
        elif isinstance(x, (str, int, float)) and not isinstance(x, bool):
            text, status, ans, tk = str(x), None, "", None
            more = {"assumption": "", "resolution_impact": ""}
        else:
            continue
        text = " ".join(text.split())
        if text:
            out.append(
                {
                    "text": text,
                    "resolved": str(status or "").lower() == "resolved",
                    "answer": " ".join(ans.split()),
                    "where": label,
                    "ticket": tk,
                    **more,
                }
            )
    return out


QUESTION_TAG = re.compile(r"\s*(?:(q\d+)\b[\s:.)–-]*)?(?:\[(?:blocking|high|low)\][\s:.–-]*)?", re.I)


def _question_key(text):
    """(A question's own id, 'q1' or '', and what it asks without its id, its priority tag and its punctuation.)"""
    m = QUESTION_TAG.match(text)
    said = text[m.end() :] if m else text
    return (m.group(1) or "").lower() if m else "", " ".join(re.sub(r"[^\w\s]", " ", said.lower()).split())


def merge_questions(items):
    """Equal text (case, spaces, punctuation and a leading `Q1 [BLOCKING]` ignored) becomes one entry listing every
    place it came from, and so does a restatement that names the question it is ("see Q1": found live, What to do listed
    a plan question and the explorer's words for it as two). A question with an id of its own is that question: one
    that only mentions another's id stays. The first wording is kept (the plan's comes first). Open wins over resolved
    where the text is equal; an answered restatement of an open question stays apart, so its answer is still read."""
    merged, by_text, index, by_id = [], {}, {}, {}
    for q in items:
        (qid, k), state = _question_key(q["text"]), q["resolved"]
        m = by_text.get(q["text"].lower()) or index.get((k, state))
        if m is None and not qid:
            named = re.findall(r"\bq\d+\b", q["text"].lower())
            m = next((by_id[i, state] for i in named if (i, state) in by_id), None)
        if m is None:
            m = {"text": q["text"], "resolved": state, "answer": q["answer"], "where": [], "ticket": q.get("ticket")}
            m.update(assumption=q.get("assumption", ""), resolution_impact=q.get("resolution_impact", ""))
            merged.append(m)
            index[k, state] = m
            if qid:
                by_id.setdefault((qid, state), m)
        by_text.setdefault(q["text"].lower(), m)
        m["resolved"] = m["resolved"] and q["resolved"]
        m["answer"] = m["answer"] or q["answer"]
        m["ticket"] = m["ticket"] or q.get("ticket")
        m["assumption"] = m["assumption"] or q.get("assumption", "")
        m["resolution_impact"] = m["resolution_impact"] or q.get("resolution_impact", "")
        if q["where"] and q["where"] not in m["where"]:
            m["where"].append(q["where"])
    return merged


def question_of(q, key, keys):
    """Whether a plan question is ticket `key`'s: its `ticket` names it, or names none of the plan's tickets (`keys`:
    untagged, or a key outside the plan). The verdict and the Jira comment read it alike (docs/GUIDE.md, PASS WITH NOTES)."""
    owner = str(q.get("ticket") or "").strip().upper()
    return owner == str(key).strip().upper() or owner not in {str(k).strip().upper() for k in keys}


def asked(c, open_qs):
    """Whether an open question is this QUESTION case's own: it names the case, the case names it ("see Q1"), or one
    says what the other says.
    Found live: What to do listed one question twice, by its text and by its case."""
    flat = lambda x: " ".join(re.sub(r"[^\w\s]", " ", core.as_text(x).lower()).split())
    said = [t for t in (flat(c.get("notes")), flat(c.get("actual"))) if len(t) >= 12]
    named = set(re.findall(r"\bq\d+\b", flat(c.get("notes")) + " " + flat(c.get("actual"))))  # "see Q1"
    for q in open_qs:
        text = flat(q["text"])
        if (
            re.search(rf"\b{re.escape(flat(c['id']))}\b", text)
            or _question_key(q["text"])[0] in named
            or any(t in text or text in t for t in said if len(text) >= 12)
        ):
            return True
    return False


def question_rank(q):
    return 0 if "[BLOCKING]" in q["text"].upper() else 1 if "[HIGH]" in q["text"].upper() else 2
