"""What memory says is untested or risky: `gaps`, `blindspots`, `hotspots`, `history` and a page's entry chain."""

from __future__ import annotations

import json
import re

from . import codemap, core, coverage

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    import sqlite3


ENTRY_DEPTH = 4
SAFE_ROUTE_RE = re.compile(
    r"[/#][\w#!/.:~%@+,=-]*(?:\?[\w/.:~%@+,=&-]*)?"
)  # a path the coordinator can single-quote into a command


def incoming_transitions(con):
    """{to_route: [(from_route, trigger)], newest first}: what entry_chain reads, for every route at once."""
    out = {}
    for x in con.execute("SELECT to_route, from_route, trigger FROM transitions ORDER BY ts DESC, rowid"):
        out.setdefault(x["to_route"], []).append((x["from_route"], x["trigger"]))
    return out


def entry_chain(con, route, max_depth=ENTRY_DEPTH, incoming=None):
    """The shortest way from a page with no record id to a detail route (`/incidents/:id/history`), over the stored
    transitions: [{from, to, trigger}, ...] from the static page down to `route`; [] for a route with no `:id`, or when
    no chain of at most `max_depth` transitions starts at one. Routes are paths on the QA app (a transition recorded
    with another host is skipped; dispatch refuses hosts outside allowedHosts too). Cycles end the search. `incoming`:
    incoming_transitions, read once."""
    if "/:id" not in route:
        return []
    seen, level = {route}, [(route, [])]
    for _ in range(max_depth):
        found = []
        for node, path in level:
            ways = (
                incoming.get(node, ())
                if incoming is not None
                else con.execute(
                    "SELECT from_route, trigger FROM transitions WHERE to_route=? ORDER BY ts DESC, rowid", (node,)
                )
            )
            for src, trigger in ways:
                if src in seen or "://" in src:
                    continue
                seen.add(src)
                way = [{"from": src, "to": node, "trigger": trigger or ""}] + path
                if "/:id" not in src:
                    return way
                found.append((src, way))
        level = found
    return []


def _pages_with_forms(con, bound):
    """The pages with something to submit: a validation rule or a write call in the code map (a shell route for its module)."""
    forms = set()  # pages with something to submit: a validation rule or a write call
    for x in con.execute("SELECT page, kind, label, value FROM codemap WHERE page != '*' AND kind IN ('rule', 'api')"):
        if (
            x["kind"] == "rule"
            or codemap.api_ref(x["value"])[0] in ("POST", "PUT", "PATCH", "DELETE")
            or codemap.api_ref(x["label"])[0] in ("POST", "PUT", "PATCH", "DELETE")
        ):
            forms.add(x["page"])
    forms |= {shell for shell, (_, module) in bound.items() if module in forms}
    return forms


@core.record
class Survey:
    """What `gaps` reads once for every page, before it ranks each one."""

    con: sqlite3.Connection
    current: str | None  # the build memory has as the current one; None: no run has read it yet
    bound: dict[str, tuple[str, str]]  # {shell route: (module id, module page)}: codemap.module_bindings
    changed: dict[str, list[str]]  # {page: its source files a commit touched since its last visit}
    carried: dict[str, str]  # {page: since when its checks on earlier builds count on this one}: coverage.carried_since
    changed_only: bool  # only the pages whose source changed are wanted
    forms: set[str]  # the pages with something to submit
    hot: dict[str, int]  # {page: its hotspot score, from its bug history}
    regressed: set[str]  # the pages with a bug that regressed
    src: coverage.Sources  # one git log per repo for the whole call
    # what each page's line reads, read once for every page
    open_bugs: dict[str, int]  # {page: its OPEN, FILED and REGRESSED bugs}
    fixed: dict[str, list[str]]  # {page: hashes of its FIXED bugs}
    rechecks: dict[str, list]  # coverage.rechecks
    settled: dict[str, dict]  # coverage.settled
    states: dict[str, list]  # coverage.states_by_page
    observed: dict[str, list]  # coverage.observed_by_route
    incoming: dict[str, list] | None  # incoming_transitions; None: no detail page to chain
    coverage: dict[str | None, dict[str, coverage.PageCoverage]]  # {build: coverage.page_coverage}, as builds come up


def _group_bugs(ctx: Survey, group, build):
    """(open bugs, hotspot score, whether one regressed, FIXED bugs not re-checked on `build`) of one page's routes."""
    fixed = [h for p in group for h in ctx.fixed.get(p, [])]
    rechecks = [x for p in group for x in ctx.rechecks.get(p, ())]
    settled = {h: b for p in group for h, b in ctx.settled.get(p, {}).items()}
    return (
        sum(ctx.open_bugs.get(p, 0) for p in group),
        sum(ctx.hot.get(p, 0) for p in group),
        any(p in ctx.regressed for p in group),
        coverage.unrechecked(fixed, rechecks, settled, build) if fixed else 0,
    )


def _ranked_page(ctx: Survey, pg):
    """[(sort key, text line, JSON entry)] for one page; [] when only changed pages are wanted and its source did not change."""
    ranked = []
    r, b = pg["route"], ctx.current or pg["build"]
    never, unread = pg["explored"] is None, pg["build"] == core.UNKNOWN
    old = not never and not unread and pg["build"] != b
    if b not in ctx.coverage:  # carried checks count only on the current build (carried_since)
        ctx.coverage[b] = coverage.page_coverage(ctx.con, b, ctx.carried if b == ctx.current else {})
    # a shell route stands for its module page too (gaps hides that one): what either holds is this page's
    group = sorted(codemap.page_group(ctx.con, r, ctx.bound))
    cov = [c for p in group if (c := ctx.coverage[b].get(p))]
    tried, targets = set().union(*(c.tried for c in cov)), set().union(*(c.targets for c in cov))
    # a duplicate save needs something to save: a page with no form or write call has no duplicate check to try
    untried = sum(h not in tried and (h != "duplicate" or r in ctx.forms) for h in core.HEURISTICS)
    untested = len(coverage.untested_rules(ctx.con, r, targets))
    open_bugs, hot, regressed, fixed_recheck = _group_bugs(ctx, group, b)
    states = len({x["state_key"] for p in group for x in coverage.due_states(ctx.con, p, b, ctx.states)})
    apis = coverage.unexercised_apis(ctx.con, r, b, ctx.bound, ctx.observed)
    src = ctx.changed.get(r, [])
    if ctx.changed_only and not src:
        return ranked
    parts = [
        "never explored"
        if never
        else "build never read"
        if unread
        else f"verified on build {pg['build']}: re-verify"
        if old
        else f"build {b}"
    ]
    if src:
        parts.append(f"source changed ({core.short(src[0], 60)}" + (f", +{len(src) - 1}" if len(src) > 1 else "") + ")")
    if fixed_recheck:
        parts.append(f"{fixed_recheck} fixed bug{'s' * (fixed_recheck != 1)} to re-check")
    if not never:  # a page never explored has every heuristic untried
        parts.append(f"{untried} untried")
    if untested:
        parts.append(f"{untested} untested field{'s' * (untested != 1)}")
    if states:
        parts.append(f"{states} unvisited state{'s' * (states != 1)}")
    if apis:
        parts.append(f"{len(apis)} unexercised endpoint{'s' * (len(apis) != 1)}")
    if open_bugs:
        parts.append(f"{open_bugs} open bug{'s' * (open_bugs != 1)}")
    if regressed:
        parts.append("a bug regressed")
    if hot >= 3:
        parts.append(f"hotspot {hot} (bug history)")
    chain = entry_chain(ctx.con, r, incoming=ctx.incoming)
    if (
        "/:id" in r
    ):  # a detail page: opened from the page that leads to it (maybe through others), else it needs a record
        parts.append(
            f"(open from {chain[0]['from']}: " + ", then ".join(h["trigger"] or "a link" for h in chain) + ")"
            if chain
            else "(needs a record id)"
        )
    # tiers: what changed or broke again first, then unexplored pages with something to submit, then pages on an
    # older build, then the rest; bug history (hotspot) and untried checks order each tier
    tier = 0 if src or regressed or fixed_recheck else 1 if never and r in ctx.forms else 2 if old else 3
    info = {
        "route": r,
        "name": pg["name"] or "",
        "tier": TIERS[tier],
        "hotspot": hot,
        "never_explored": never,
        "old_build": old,
        "changed": bool(src),
        "changed_files": src,
        "unrechecked_fixed": fixed_recheck,
        "untried": untried,
        "untested_fields": untested,
        "unvisited_states": states,
        "unexercised_apis": apis,
        "open_bugs": open_bugs,
        "risk_reasons": parts,
    }
    if chain:
        info |= {"entry_route": chain[0]["from"], "entry_trigger": chain[0]["trigger"], "entry_chain": chain}
    ranked.append(
        (
            (tier, -hot, -(untried + untested + states + len(apis)), -open_bugs, r),
            f'- {r} "{core.short(pg["name"] or "", 60)}": ' + "; ".join(parts),
            info,
        )
    )
    return ranked


def _survey(con, pages, current, bound, changed_only=False, routes=None):
    """(Survey, repos git couldn't read) of `pages`: what `gaps` reads once before it ranks each page. `routes`: the
    pages (with their module and shell pages) the reads are limited to; None reads every page."""
    verified = coverage.last_visits(con, pages)
    src = coverage.Sources(coverage.git_floor(con, verified, current, routes), {})
    changed, unchecked = coverage.source_changes(con, verified, src)
    on = f" AND page IN ({','.join('?' * len(routes))})" if routes is not None else ""
    args = tuple(routes or ())
    fixed: dict[str, list[str]] = {}
    for page, h in con.execute("SELECT page, hash FROM bugs WHERE status='FIXED'" + on, args):
        fixed.setdefault(page, []).append(h)
    ctx = Survey(
        con=con,
        current=current,
        bound=bound,
        changed=changed,
        carried=coverage.carried_since(con, current, routes, src),  # the same git log answers every page
        changed_only=changed_only,
        forms=_pages_with_forms(con, bound),
        hot=_hotspots(con),
        regressed={p for (p,) in con.execute("SELECT DISTINCT page FROM bugs WHERE status='REGRESSED'" + on, args)},
        src=src,
        open_bugs=dict(
            con.execute(
                f"SELECT page, count(*) FROM bugs WHERE status IN (?,?,?){on} GROUP BY page", (*core.VISIBLE, *args)
            ).fetchall()
        ),
        fixed=fixed,
        rechecks=coverage.rechecks(con, routes) if fixed else {},
        settled=coverage.settled(con, src, routes) if fixed else {},
        states=coverage.states_by_page(con, routes),
        observed=coverage.observed_by_route(con, routes),
        incoming=incoming_transitions(con) if any("/:id" in pg["route"] for pg in pages) else None,
        coverage={},
    )
    return ctx, unchecked


RISK_ITEMS = 8  # list items a route_risk entry gives per key


def route_risk(con, routes):
    """[{route, …}]: per route memory has (a plan's top candidate routes), what makes it risky, from the reads `gaps`
    ranks pages by: bug history (hotspot, open, regressed, FIXED ones not re-checked), source changed since the last
    visit, untested rules (the page's and the linked server's), unvisited states, unexercised endpoints, what runs
    left untested again and again, and the way in to a detail page. Keys with nothing to say are left out, and so is
    a route with nothing at all; console signals never are in it (mostly noise)."""
    bound = codemap.module_bindings(con)
    wanted = list(dict.fromkeys(core.norm_route(r) for r in routes if r and r != "*"))
    rows = {
        pg["route"]: pg
        for pg in con.execute("SELECT route, name, build, last_verified, explored FROM pages WHERE route != '*'")
    }
    pages = [rows[r] for r in wanted if r in rows]
    if not pages:
        return []
    group_of = {pg["route"]: sorted(codemap.page_group(con, pg["route"], bound)) for pg in pages}
    ctx, _ = _survey(
        con, pages, core.meta(con, "build"), bound, routes=sorted({p for g in group_of.values() for p in g})
    )
    deferred: dict[str, list] = {}
    for x in con.execute(
        "SELECT page, category, text, seen_runs FROM blind_spots WHERE resolved=0 AND seen_runs >= 2 "
        "ORDER BY seen_runs DESC, last_seen DESC, rowid"
    ):
        deferred.setdefault(x["page"], []).append(
            {"category": x["category"], "text": x["text"], "runs": x["seen_runs"]}
        )
    out = []
    for pg in pages:
        info = next(iter(_ranked_page(ctx, pg)), (None, None, {}))[2]
        r, group, b = pg["route"], group_of[pg["route"]], ctx.current or pg["build"]
        cov = [c for p in group if (c := ctx.coverage.get(b, {}).get(p))]
        targets = set().union(*(c.targets for c in cov))
        entry = {
            "hotspot": info.get("hotspot"),
            "open_bugs": info.get("open_bugs"),
            "regressed": any(p in ctx.regressed for p in group) or None,
            "unrechecked_fixed": info.get("unrechecked_fixed"),
            "changed_files": (info.get("changed_files") or [])[:RISK_ITEMS],
            "untested_rules": coverage.untested_rules(con, r, targets)[:RISK_ITEMS],
            "unvisited_states": list(
                dict.fromkeys(x["state_key"] for p in group for x in coverage.due_states(con, p, b, ctx.states))
            )[:RISK_ITEMS],
            "unexercised_apis": (info.get("unexercised_apis") or [])[:RISK_ITEMS],
            "not_tested": [
                f"{x['category']}: {x['text']} ({x['runs']} runs)" for x in _group_deferrals(deferred, group)
            ][:RISK_ITEMS],
            "entry_chain": info.get("entry_chain"),
        }
        entry = {k: v for k, v in entry.items() if v}
        if entry:
            out.append({"route": r, **entry})
    return out


def gaps(con, changed_only=False, top=None, as_json=False):
    """`gaps`: every page, the most urgent to explore first: never explored, its source changed since the last visit,
    verified on an older build, un-rechecked FIXED bugs, then the most untried heuristics and untested fields, then open bugs."""
    bound = codemap.module_bindings(con)
    rows = con.execute("SELECT route, name, build, last_verified, explored FROM pages WHERE route != '*'").fetchall()
    # module pages: users open their shell route, which stands for both (once memory has that page)
    mounted = {m for s, (_, m) in bound.items() if s in {pg["route"] for pg in rows}}
    pages = [pg for pg in rows if pg["route"] not in mounted or pg["route"] in bound]
    current = core.meta(con, "build")
    if not pages:
        if as_json:
            return json.dumps({"build": current or core.UNKNOWN, "pages": [], "unchecked_repos": []}, indent=1)
        return "no pages yet: /qa-sdet:qa-init maps them from the source, or /qa-sdet:qa-explore <route> visits one"
    ctx, unchecked = _survey(con, pages, current, bound, changed_only)
    ranked = []
    for pg in pages:
        ranked += _ranked_page(ctx, pg)
    ranked.sort(key=lambda x: x[0])
    shown = ranked[:top] if top is not None else ranked
    if as_json:  # for batch runs: only pages an explorer can open; detail pages are named apart
        can_open = lambda i: (
            SAFE_ROUTE_RE.fullmatch(i["route"])
            and ("/:id" not in i["route"] or SAFE_ROUTE_RE.fullmatch(i.get("entry_route") or ""))
        )
        openable = [x[2] for x in ranked if can_open(x[2])]
        unsafe = [x[2]["route"] for x in ranked if not SAFE_ROUTE_RE.fullmatch(x[2]["route"])]
        return json.dumps(
            {
                "build": current or core.UNKNOWN,
                "pages": openable[:top] if top is not None else openable,
                "needs_id": [x[2]["route"] for x in ranked if not can_open(x[2]) and x[2]["route"] not in unsafe],
                "unsafe": unsafe,  # a route the coordinator can't single-quote into a command
                "unchecked_repos": unchecked,
            },
            indent=1,
        )
    if not shown:
        return "no pages with source changes since their last visit"
    limit = top if top is not None else 20
    out = [f"PAGES TO EXPLORE (most urgent first; current build {current or 'unknown'}):"] + [
        x[1] for x in shown[:limit]
    ]
    if len(shown) > limit:
        out.append(f"(+{len(shown) - limit} more)")
    out += [f"source changes not checked for {repo} (not a git repo, or git failed)" for repo in unchecked]
    route = next((r for r in (x[2]["route"] for x in shown) if "/:id" not in r and SAFE_ROUTE_RE.fullmatch(r)), None)
    if route is not None:
        return "\n".join(out + [f"Next: /qa-sdet:qa-explore '{route}'"])
    way_in = lambda e: SAFE_ROUTE_RE.fullmatch(e["route"]) and SAFE_ROUTE_RE.fullmatch(e.get("entry_route") or "")
    if detail := next((x[2] for x in shown if way_in(x[2])), None):
        return "\n".join(
            out + [f"Next: /qa-sdet:qa-explore '{detail['route']}' (opened from '{detail['entry_route']}')"]
        )
    return "\n".join(out + ["Next: these pages need a record id: /qa-sdet:qa-explore '<a real record URL>'"])


def _write_errors_untried(con, route, build, bound=None, observed=None):
    """['POST /api/zones'] writes (POST, PUT, PATCH) the page's runs sent on `build` that only ever got a 2xx: the
    server's refusal of bad input was never provoked. `observed`: coverage.observed_by_route, read once."""
    group = sorted(codemap.page_group(con, route, bound))
    observed = coverage.observed_by_route(con, group) if observed is None else observed
    seen, week = {}, core.week_ago()
    for r in group:
        for x in observed.get(r, ()):
            if coverage.on_build(x["build"], x["ts"], build, week):
                seen.setdefault((x["method"], x["path"]), set()).add(x["status_class"])
    return sorted(
        f"{m} {p}"
        for (m, p), k in seen.items()
        if m in ("POST", "PUT", "PATCH") and "2xx" in k and not k & {"4xx", "5xx"}
    )


def _group_deferrals(deferred, group):
    """The `not_tested` deferrals of one page's routes (a shell route's and its module page's), one per category and
    text (case aside) with its most runs, the most first."""
    out: dict[tuple[str, str], dict] = {}
    for p in group:
        for x in deferred.get(p, ()):
            key = (x["category"], x["text"].lower())
            if key not in out or x["runs"] > out[key]["runs"]:
                out[key] = x
    return sorted(out.values(), key=lambda x: -x["runs"])


def blindspots(con, route=None, as_json=False):
    """What the runs left unchecked, per page (the most first) or for one route: mapped endpoints no run observed on the
    current build, writes that only ever got a 2xx, unvisited in-page states, and `not_tested` lines 2+ runs repeated;
    `systemic` are deferrals that hit 2+ pages (one blocker: --faults, a role, test data). Hints, never verdicts."""
    bound = codemap.module_bindings(con)
    current = core.meta(con, "build")
    only = core.norm_route(route) if route else None
    rows = con.execute("SELECT route, build FROM pages WHERE route != '*'").fetchall()
    mounted = {m for s, (_, m) in bound.items() if s in {pg["route"] for pg in rows}}
    pages = [  # a shell route stands for its module page: either one names the page
        pg
        for pg in rows
        if (pg["route"] not in mounted or pg["route"] in bound)
        and (only is None or only in codemap.page_group(con, pg["route"], bound))
    ]
    out, observed, states, deferred = [], coverage.observed_by_route(con), coverage.states_by_page(con), {}
    for x in con.execute(
        "SELECT page, category, text, seen_runs FROM blind_spots WHERE resolved=0 AND seen_runs >= 2 "
        "ORDER BY seen_runs DESC, last_seen DESC, rowid"
    ):
        deferred.setdefault(x["page"], []).append(
            {"category": x["category"], "text": x["text"], "runs": x["seen_runs"]}
        )
    for pg in pages:
        r, b = pg["route"], current or pg["build"]
        group = sorted(codemap.page_group(con, r, bound))
        item = {
            "route": r,
            "build": b,
            "unexercised_apis": coverage.unexercised_apis(con, r, b, bound, observed),
            "untested_write_errors": _write_errors_untried(con, r, b, bound, observed),
            "unvisited_states": list(
                dict.fromkeys(x["state_key"] for p in group for x in coverage.due_states(con, p, b, states))
            ),
            "not_tested": _group_deferrals(deferred, group),
        }
        if any(item[k] for k in ("unexercised_apis", "untested_write_errors", "unvisited_states", "not_tested")):
            out.append(item)
    out.sort(
        key=lambda i: (
            -sum(len(i[k]) for k in ("unexercised_apis", "untested_write_errors", "unvisited_states", "not_tested")),
            i["route"],
        )
    )
    systemic = (
        [
            {"category": c, "text": t, "pages": n}
            for c, t, n in con.execute(
                "SELECT category, min(text), count(DISTINCT page) FROM blind_spots WHERE resolved=0 GROUP BY category, lower(text) "
                "HAVING count(DISTINCT page) >= 2 ORDER BY 3 DESC, 1, 2"
            )
        ]
        if only is None
        else []
    )
    if as_json:
        return json.dumps({"build": current or core.UNKNOWN, "pages": out, "systemic": systemic}, indent=1)
    if not out and not systemic:
        return f"no blind spots recorded for {only}" if only else "no blind spots recorded yet"
    lines = [f"BLIND SPOTS (what runs left unchecked on build {current or 'unknown'}; hints, never verdicts):"]
    for i in out:
        lines.append(f"{i['route']}:")
        for key, head in (
            ("unexercised_apis", "mapped in the code, not observed on this build"),
            ("untested_write_errors", "writes that only ever got a 2xx (server-side validation never provoked)"),
            ("unvisited_states", "in-page states nobody opened"),
        ):
            if i[key]:
                lines.append(f"  {head}: " + "; ".join(i[key]))
        if i["not_tested"]:
            lines.append(
                "  left untested again and again: "
                + "; ".join(f"{x['category']}: {x['text']} ({x['runs']} runs)" for x in i["not_tested"])
            )
    if systemic:
        lines.append(
            "ONE BLOCKER ON SEVERAL PAGES: "
            + "; ".join(f"{x['category']}: {x['text']} ({x['pages']} pages)" for x in systemic)
        )
    return "\n".join(lines)


TIERS = ("changed or regressed", "new, with forms", "old build", "current")
SEVERITY_WEIGHT = {"critical": 4, "high": 3, "medium": 2, "low": 1}


def _hotspots(con):
    """{page: score} from its bug history: each bug by severity (CRITICAL 4 … LOW 1; INVALID never), +4 for a bug that
    regressed, +1 per build a check failed on. Deterministic, and shown as is (gaps, hotspots)."""
    return _bug_history(con)[0]


def _bug_history(con):
    """(_hotspots' {page: score}, {page: {severity word: bugs}}, {page: regressions}, {page: builds a check failed on})
    from one read of bugs and one of coverage."""
    score, sev, reg = {}, {}, {}
    for x in con.execute("SELECT page, severity, status, regressed_count FROM bugs WHERE status != 'INVALID'"):
        regressions = max(x["regressed_count"] or 0, int(x["status"] == "REGRESSED"))
        words = core.norm(x["severity"]).split()
        w = SEVERITY_WEIGHT.get((words or [""])[0], 1) + 4 * regressions
        score[x["page"]] = score.get(x["page"], 0) + w
        k, bugs = (words or ["unrated"])[0], sev.setdefault(x["page"], {})
        bugs[k] = bugs.get(k, 0) + 1
        reg[x["page"]] = reg.get(x["page"], 0) + regressions
    fails = dict(
        con.execute("SELECT page, count(DISTINCT build) FROM coverage WHERE result='fail' GROUP BY page").fetchall()
    )
    for page, n in fails.items():
        score[page] = score.get(page, 0) + n
    return score, sev, reg, fails


def hotspots(con, top=10, as_json=False):
    """Pages ranked by bug history (the score gaps breaks ties with), with what makes it up."""
    (score, sev, reg, fails), rows = _bug_history(con), []
    for page in sorted(score, key=lambda p: (-score[p], p))[:top]:
        rows.append(
            {
                "page": page,
                "score": score[page],
                "bugs": sev.get(page, {}),
                "regressions": reg.get(page, 0),
                "failed_builds": fails.get(page, 0),
            }
        )
    if as_json:
        return json.dumps(rows, indent=1)
    if not rows:
        return "no bug history yet"
    return "\n".join(
        ["HOTSPOTS (bug history: severity CRITICAL 4 ... LOW 1, +4 per regression, +1 per build a check failed):"]
        + [
            f"- {r['page']}: {r['score']} (bugs {', '.join(f'{n} {k}' for k, n in sorted(r['bugs'].items())) or 'none'}"
            f"; {r['regressions']} regressed; failed on {r['failed_builds']} build(s))"
            for r in rows
        ]
    )


def history(con, route=None, builds=5, as_json=False):
    """Build over build (newest first: runs, pages, cases, bugs new / fixed / regressed), or one page's run timeline."""
    plural = lambda n, w: f"{n} {w}{'s' * (n != 1)}"
    if route:
        page = core.norm_route(route)
        runs = []
        for x in con.execute("SELECT * FROM runs ORDER BY coalesce(ts, '') DESC, rowid"):  # newest first
            if core.norm_route(x["target"]) == page:
                runs.append(x)
                if len(runs) == 20:
                    break
        if as_json:
            return json.dumps({"page": page, "runs": [dict(x) for x in runs]}, indent=1)
        return (
            "\n".join(
                [f"HISTORY of {page} (newest first):"]
                + [
                    f"- {str(x['ts'])[:10]} build {x['build']} {x['mode'] or ''} {x['status'] or '?'}: cases {x['cases_pass']} pass / "
                    f"{x['cases_fail']} fail / {x['cases_blocked']} blocked, {plural(x['bugs_found'], 'bug')}"
                    + (f" — {core.short(x['summary'], 80)}" if x["summary"] else "")
                    for x in runs
                ]
            )
            if runs
            else f"no runs on {page} yet"
        )
    out = []
    top = con.execute(
        "SELECT build, max(ts) FROM runs GROUP BY build ORDER BY max(ts) DESC LIMIT ?", (builds,)
    ).fetchall()
    keys = [b for b, _ in top]
    marks = ",".join("?" * len(keys))
    by_build: dict = {}
    for x in con.execute(
        f"SELECT build, target, cases_pass, cases_fail, cases_blocked FROM runs WHERE build IN ({marks})", keys
    ):
        by_build.setdefault(x["build"], []).append(x)
    count = lambda sql: dict(con.execute(sql.format(marks), keys).fetchall())
    new = count("SELECT first_build, count(*) FROM bugs WHERE first_build IN ({}) AND status != 'INVALID' GROUP BY 1")
    fixed = count("SELECT fixed_build, count(*) FROM bugs WHERE fixed_build IN ({}) GROUP BY 1")
    # a regression on the build of the run that regressed the bug: it stays there when the bug is seen again or fixed
    back = count(
        "SELECT r.build, count(*) FROM bugs b JOIN runs r ON r.id=b.regressed_by "
        "WHERE r.build IN ({}) AND b.status != 'INVALID' GROUP BY 1"
    )
    for b, last in top:
        rs = by_build.get(b, [])
        out.append(
            {
                "build": b,
                "last_run": last,
                "runs": len(rs),
                "pages": len({core.norm_route(x["target"]) for x in rs}),
                "cases_pass": sum(x["cases_pass"] or 0 for x in rs),
                "cases_fail": sum(x["cases_fail"] or 0 for x in rs),
                "cases_blocked": sum(x["cases_blocked"] or 0 for x in rs),
                "new_bugs": new.get(b, 0),
                "fixed": fixed.get(b, 0),
                "regressed": back.get(b, 0),
            }
        )
    if as_json:
        return json.dumps({"builds": out}, indent=1)
    if not out:
        return "no runs yet"
    return "\n".join(
        ["BUILD OVER BUILD (newest first):"]
        + [
            f"- build {x['build']}: {plural(x['runs'], 'run')} on {plural(x['pages'], 'page')}; cases {x['cases_pass']} pass / "
            f"{x['cases_fail']} fail / {x['cases_blocked']} blocked; {plural(x['new_bugs'], 'new bug')}, {x['fixed']} fixed, "
            f"{x['regressed']} regressed"
            for x in out
        ]
    )
