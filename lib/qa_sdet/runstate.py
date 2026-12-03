"""Where a run folder stands and what comes next: `plan-find` (plan reuse, --resume and --retest state) and
the next action after each explorer (teardown prints it)."""

import json
import re
import time
from pathlib import Path

from . import core, results, workspace


def _clip(s, n):
    """short() cut back to the last word so a number or name is never cut in half."""
    s = " ".join(str(s or "").split())
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    return (cut[: cut.rfind(" ")] if " " in cut[n // 2 :] else cut).rstrip(" ,;:") + "…"


def plan_folders(qa_out):
    """Run folders with a plan.json, the most recently changed first (plan or a run file; not the folder, which a
    re-rendered REPORT.md or an editor's swap file touches): plan-find's latest run and the inbox's Last QA come from
    the same order."""
    dirs = [
        p
        for p in qa_out.iterdir()
        if p.is_dir() and not p.is_symlink() and p.name not in core.RUN_ROOTS_ONLY and (p / ".data/plan.json").is_file()
    ]
    when = lambda p: max(
        (results.mtime(x) for x in [p / ".data" / "plan.json", *(p / ".data").glob("run-*.json")] if x.exists()),
        default=0.0,
    )
    return sorted(dirs, key=lambda p: (when(p), p.name), reverse=True)


def _spell(route):
    """A route as dispatch keys it: path and query (/list?a=1 and /list?a=2 are two briefs, run files and --cases)."""
    k = core.route_key(route)
    return k[0] + (f"?{k[1]}" if k[0] and k[1] else "")


def _shell_routes(routes):
    """{route: the shell route dispatch opens it at} for the module pages among `routes` (ops.dispatch: their run files
    name the shell route), from the memory DB read-only; {} without one."""
    from . import codemap

    if not routes:
        return {}
    import sqlite3

    try:
        con = core.connect_ro()
    except (OSError, sqlite3.Error):
        return {}
    if con is None:
        return {}
    try:
        return {r: _spell(s[0]) for r in routes if (s := codemap.shell_alias(con, core.norm_route(r)))}
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def _route_progress(cases, runs, shell):
    """(routes still to finish, routes done), spelled as dispatch keys them. A route is unfinished when its run ended
    blocked or incomplete, ran on an older build than the newest run, or left a case BLOCKED or NOT_RUN. `shell`
    ({route: shell route}, _shell_routes): a module page's run file names the shell route it was opened at."""
    # routes as dispatch keys them (path and query: /list?a=1 and /list?a=2 are two briefs and run files), spelled so a
    # --resume dispatch of one finds its brief, cases and run file again
    routes_order = []
    for c in cases:
        k = core.route_key(c.get("route"))
        if k[0] and k not in routes_order:
            routes_order.append(k)
    run_status_by_route, run_build_by_route = {}, {}
    for _, r in runs:
        k = core.route_key(r.get("target"))
        if k[0]:
            run_status_by_route[k], run_build_by_route[k] = results.first_word(r.get("status")), r.get("build")
    of = lambda by, k: by.get(k, by.get((k[0], ""), by.get(core.route_key(shell.get(k[0])))))
    now = results.now_build(runs)
    incomplete = []
    for k in routes_order:
        rcases = [c for c in cases if core.route_key(c.get("route")) == k]
        if (
            of(run_status_by_route, k) in ("blocked", "incomplete")
            or results.older_build(of(run_build_by_route, k), now)  # a new build's re-run stopped before this page
            or any(c["status"] in ("BLOCKED", "NOT_RUN") for c in rcases)
        ):
            incomplete.append(k)
    spell = lambda k: k[0] + (f"?{k[1]}" if k[1] else "")
    completed = [spell(k) for k in routes_order if k not in incomplete]
    incomplete = [spell(k) for k in incomplete]
    return incomplete, completed


def _retest_lists(cases, trusted, case_build, builds, plan, tickets):
    """(the cases a retest runs again, the passes it carries on as prior passes: this run's trusted ones, then those an
    earlier retest already carried)."""
    retest = [
        {
            "id": c["id"],
            "ticket": c.get("ticket") or "",
            "ac": c.get("ac") or "",
            "route": _spell(c.get("route")),  # the --route its --cases dispatch takes (qa-run, --retest)
            "status": c["status"],
            "title": c.get("title") or "",
        }
        for c in cases
        if not trusted(c)
    ]
    passed = [
        {
            "id": c["id"],
            "ticket": c.get("ticket") or "",
            "ac": c.get("ac") or "",
            "route": core.norm_route(c.get("route")) or "",
            "title": c.get("title") or "",
            "build": case_build.get(c["id"]) or (builds[-1] if builds else core.UNKNOWN),
        }
        for c in cases
        if trusted(c)
    ]
    # an earlier retest's prior passes, not re-run here: carried on, or a chained retest would drop them
    ids = {c["id"] for c in cases}
    passed += [
        {
            "id": str(c["id"]),
            "ticket": c.get("ticket") or "",
            "ac": c.get("ac") or "",
            "route": core.norm_route(c.get("route")) or "",
            "title": core.as_text(c.get("title")),
            "build": core.as_text(c.get("build")) or core.UNKNOWN,
        }
        for c in results.prior_passed(plan, tickets)
        if isinstance(c.get("id"), (str, int))
        and not isinstance(c["id"], bool)
        and str(c["id"])
        and str(c["id"]) not in ids
    ]
    return retest, passed


def _run_state(run_dir):
    """Per-route and per-case state of one run folder, or None if plan.json is missing/unreadable."""
    run_dir = Path(run_dir).resolve()
    plan_file = run_dir / ".data" / "plan.json"
    if not plan_file.is_file():
        return None
    d = results.load_run(run_dir)
    plan, runs = d["plan"], d["runs"]
    if not plan:
        return None
    tickets = [t["key"] for t in results.plan_tickets(plan)]
    cases = results.merged_cases(plan, runs)
    counts = {s: sum(c["status"] == s for c in cases) for s in core.CASE_STATUSES}
    builds = sorted(
        {core.norm_build(r.get("build")) for _, r in runs if core.norm_build(r.get("build")) != core.UNKNOWN}
    )
    case_build = {}
    for _, r in runs:
        b = core.norm_build(r.get("build"))
        for x in results.entries(r, "cases"):
            if x.get("id") not in (None, "") and not isinstance(x.get("id"), bool):  # a kept result: its own build
                case_build[str(x["id"])] = core.norm_build(x["build"]) if isinstance(x.get("build"), str) else b
    routes = {core.norm_route(c.get("route")) for c in cases if "://" not in str(c.get("route") or "")}
    incomplete, completed = _route_progress(cases, runs, _shell_routes(sorted(routes - {""})))
    # verdict()'s rules per case: a PASS that a run ended BLOCKED reported (or ran on its page), or on the page of (or
    # naming) a CONFIRMED CRITICAL/HIGH bug of its ticket that no retested case names, is retested: a partial retest must
    # not make it a prior pass and drop the reason the ticket didn't pass
    bugs = results.run_bugs(runs)
    rechecked = set().union(*(results.case_bugs(c) for c in cases if c["status"] != "PASS"))
    tkey = lambda c: c.get("ticket") if isinstance(c.get("ticket"), str) else None  # a list ticket is no plan ticket's
    serious = {
        t: [
            b
            for b in results.ticket_bugs(t, cases, bugs, tickets)
            if results.is_serious(b) and not results.bug_refs(b) & rechecked
        ]
        for t in {tkey(c) for c in cases}
    }

    def trusted(c):
        rt = core.norm_route(c.get("route"))
        return (
            c["status"] == "PASS"
            and not d["unread"]
            and not results.blocked_runs([c], runs)
            and not any(
                (rt and rt in (b.get("route"), b.get("target"))) or results.bug_refs(b) & results.case_bugs(c)
                for b in serious[tkey(c)]
            )
        )

    retest, passed = _retest_lists(cases, trusted, case_build, builds, plan, tickets)
    zero_exec = (
        bool(runs)
        and all(c["status"] in ("BLOCKED", "NOT_RUN") for c in cases)
        and all(results.first_word(r.get("status")) == "blocked" for _, r in runs)
    )
    kind = str(plan.get("kind") or "")
    return {
        "run_dir": str(run_dir),
        "name": run_dir.name,
        "plan_file": str(plan_file),
        "kind": kind,
        "tickets": tickets,
        "has_runs": bool(runs),
        "zero_executed": zero_exec,
        "builds": builds,
        "total_cases": len(cases),
        "counts": counts,
        "incomplete_routes": incomplete,
        "completed_routes": completed,
        "retest_cases": retest,
        "passed_cases": passed,
        "can_resume": kind == "ticket" and bool(incomplete),
        "can_retest": bool(cases) and bool(runs),
    }


def _named_run(proj, run_dir):
    """`--run`: a path, or a run folder's name: qa-out's, else qa-out/runs/'s, else a ticket key's one folder
    (`--run PROJ-1` for qa-out/PROJ-1-<slug>/) (resolved)."""
    target = Path(run_dir)
    if not target.is_absolute() and not target.exists():
        mine = proj / "qa-out" / target
        target = mine if mine.exists() else proj / "qa-out" / "runs" / target
        if not target.exists() and (own := _own_folder(proj / "qa-out", str(run_dir))):
            target = own
    return target.resolve()


def _own_folder(qa_out, key):
    """The one folder of ticket `key` in qa_out (workspace.ticket_folders_for), or None; BadInput when it has two."""
    found = workspace.ticket_folders_for(qa_out, key)
    if len(found) > 1:
        raise core.BadInput(
            f"plan-find: several folders for {key.strip().upper()} in {qa_out}: {', '.join(p.name for p in found)} "
            "(keep one: merge the others into it or move them away, or name one with --run <folder>)"
        )
    return found[0] if found else None


def plan_find(project, keys=None, run_dir=None):
    """Find the newest reusable plan and/or latest ticket run for `keys`, or inspect a specific `--run` folder."""
    proj = workspace.project_dir(project)
    if run_dir is not None:
        target = _named_run(proj, run_dir)
        if not target.is_dir() or not core.is_run_dir(target):
            raise core.BadInput(f"plan-find: not a run folder (qa-out/<run>/ or qa-out/runs/<run>/): {run_dir}")
        st = _run_state(target)
        if st is None:
            raise core.BadInput(f"plan-find: missing or unreadable plan.json in {target}")
        reusable = st if (st["kind"] in ("analysis", "plan") or not st["has_runs"] or st["zero_executed"]) else None
        return {"reusable_plan": reusable, "latest_run": st}
    want = {k.strip().upper() for k in (keys or []) if k and str(k).strip()}
    if not want:
        raise core.BadInput("plan-find: give --keys K1,K2 or --run DIR")
    qa_out = proj / "qa-out"
    if not qa_out.is_dir():
        return {"reusable_plan": None, "latest_run": None}
    key = next(iter(want)) if len(want) == 1 else ""  # several keys: a combined run, found as before
    mine = _own_folder(qa_out, key) if key else None  # qa-out/<KEY>-<slug>/ or a legacy qa-out/<KEY>/
    st = _run_state(mine) if mine else None
    reusable_kind = lambda s: (
        s["kind"] in ("analysis", "plan") or (s["kind"] == "ticket" and (not s["has_runs"] or s["zero_executed"]))
    )
    if (
        st and st["has_runs"]
    ):  # the ticket's folder is its run, re-run in place; its plan is reusable as long as nothing ran
        return {"reusable_plan": st if reusable_kind(st) else None, "latest_run": st}
    # no folder of its own (yet), or one nothing ran in (qa-plan, --review): an older dated or combined run, as before
    dirs = plan_folders(qa_out)
    reusable, latest = (st if st and reusable_kind(st) else None), None
    for p in dirs:
        other = _run_state(p)
        if not other:
            continue
        have = {k.strip().upper() for k in other["tickets"]}
        if reusable is None and have == want and reusable_kind(other):
            reusable = other
        # the newest run that tested them, alone or with other tickets (PROJ-101 of PROJ-100+101: its slice, TC ids
        # kept): an older run of the ticket alone must not hide what a newer multi-ticket run found
        if latest is None and other["kind"] == "ticket" and other["has_runs"] and want <= have:
            latest = other if have == want else _slice(other, want)
        if reusable and latest:
            break
    return {"reusable_plan": reusable, "latest_run": latest or st}  # st: the ticket's own folder, if it has one


def block_scope(run):
    """What a BLOCKED run blocks: its block_scope, else read from its summary (the explorer's start reports the sign-in
    and browser failures in fixed words); anything else blocks just its page."""
    from . import ingest

    said = str(run.get("block_scope") or "").strip().lower()
    if said in ingest.BLOCK_SCOPES:
        return said
    text = str(run.get("summary") or "").lower()
    if re.search(r"session expired|qa-login|\bsso\b|sign-?in", text):
        return "session"
    if re.search(r"browser profile in use|can't start|browser tool failed|kill-all", text):
        return "browser"
    return "page"


def next_action(run_dir, slug):
    """{action: continue | recover_sso | abort, block_scope, reason} for the coordinator after the explorer of
    run-<slug>.json: a page blocker doesn't stop the other routes (two in a row do: the app may be down), a sign-in
    blocker is recovered with qa-login (the skill does it once per run), a browser one or a missing run file stops.
    The row of page blockers is counted from these calls (.data/next-action.json) and starts again after an abort, so
    a --resume of the same folder isn't stopped by the run files of the session that stopped."""
    data = Path(run_dir) / ".data"
    f, state_file = data / f"run-{slug}.json", data / "next-action.json"
    prev = results.load_json(state_file, [])
    prev = prev if isinstance(prev, dict) else {}
    mtime = results.mtime(f)
    again = (prev.get("slug"), prev.get("mtime")) == (slug, mtime)  # asked again about the same result
    streak = prev.get("before" if again else "streak")
    streak = streak if isinstance(streak, int) and not isinstance(streak, bool) else 0
    at = prev.get("at") if isinstance(prev.get("at"), (int, float)) else None
    others = at is not None and any(
        results.mtime(b) > at for b in data.glob("brief-*.md") if b.name != f"brief-{slug}.md"
    )
    if not again and (others or (prev.get("slug") == slug and prev.get("action") != "recover_sso")):
        streak = 0  # another route was dispatched and never answered, or this one runs again: a session stopped
    if not again and not streak:
        # one folder per ticket: the ticket before may have ended on a page blocker
        # shortcut: "in a row" is an answer at most 5 minutes before this dispatch; a run id per session would say it
        # only the newest answer before this dispatch counts, and only when no route of this folder was answered since:
        # a page that ran in between breaks the row
        began, last = results.mtime(data / f"brief-{slug}.md"), {}
        for other in Path(run_dir).parent.glob("*/.data/next-action.json"):
            o = results.load_json(other, []) if other != state_file else {}
            o = o if isinstance(o, dict) else {}
            if isinstance(o.get("at"), (int, float)) and last.get("at", float("-inf")) < o["at"] <= began:
                last = o
        o_at, o_streak = last.get("at"), last.get("streak")
        if (
            isinstance(o_at, (int, float))
            and (at is None or at < o_at)
            and last.get("action") == "continue"
            and isinstance(o_streak, int)
            and not isinstance(o_streak, bool)
            and 0 <= began - o_at < 300
        ):
            streak = max(streak, o_streak)

    def answer(out, new_streak):
        core.write(
            state_file,
            json.dumps(
                {
                    "slug": slug,
                    "mtime": mtime,
                    "before": streak,
                    "streak": new_streak,
                    "action": out["action"],
                    "at": time.time(),
                }
            )
            + "\n",
        )
        return out

    run = results.load_json(f, [])
    if not isinstance(run, dict) or results.earlier_attempt(data, slug):
        return answer({"action": "abort", "block_scope": "browser", "reason": "explorer ended without a run file"}, 0)
    if results.first_word(run.get("status")) != "blocked":
        return answer(
            {"action": "continue", "block_scope": None, "reason": f"run-{slug}.json is {run.get('status') or '?'}"}, 0
        )
    scope, why = block_scope(run), _clip(run.get("summary"), 120)
    if scope == "session":
        return answer({"action": "recover_sso", "block_scope": scope, "reason": why}, streak)
    if scope == "browser":
        return answer({"action": "abort", "block_scope": scope, "reason": why}, 0)
    if streak + 1 >= 2:
        return answer(
            {
                "action": "abort",
                "block_scope": scope,
                "reason": f"{streak + 1} pages in a row blocked (the QA app may be down): {why}",
            },
            0,
        )
    return answer({"action": "continue", "block_scope": scope, "reason": why}, streak + 1)


def _slice(st, want):
    """A run state cut to the tickets in `want`: its cases, routes and counts; `subset_of` names the run's tickets."""
    mine = lambda c: str(c.get("ticket") or "").strip().upper() in want
    retest, passed = [c for c in st["retest_cases"] if mine(c)], [c for c in st["passed_cases"] if mine(c)]
    routes = {c["route"] for c in retest + passed if c.get("route")}
    return {
        **st,
        "subset_of": st["tickets"],
        "tickets": [k for k in st["tickets"] if k.strip().upper() in want],
        "retest_cases": retest,
        "passed_cases": passed,
        "total_cases": len(retest) + len(passed),
        "incomplete_routes": [r for r in st["incomplete_routes"] if _spell(r) in {c["route"] for c in retest}],
        "completed_routes": [r for r in st["completed_routes"] if core.norm_route(r) in routes],
    }
