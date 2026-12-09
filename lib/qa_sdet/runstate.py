"""Where a run folder stands and what comes next: `plan-find` (plan reuse, --resume and --retest state) and
the next action after each explorer (teardown prints it)."""

import json
import re
import time
from pathlib import Path

from . import core, plan_file, precheck, results, run_folder, scrub, workspace


def _clip(s, n):
    """short() cut back to the last word so a number or name is never cut in half."""
    s = " ".join(str(s or "").split())
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    return (cut[: cut.rfind(" ")] if " " in cut[n // 2 :] else cut).rstrip(" ,;:") + "…"


def plan_folders(qa_out):
    """Run folders with a plan.json (in tickets/ and at qa-out's top), the most recently changed first (plan or a run
    file; not the folder, which a re-rendered REPORT.md or an editor's swap file touches): plan-find's latest run and
    the inbox's Last QA come from the same order."""
    dirs = [p for p in workspace.ticket_and_plan_dirs(qa_out) if run_folder.plan(p).is_file()]
    when = lambda p: max(
        (results.mtime(x) for x in [run_folder.plan(p), *run_folder.run_files(p)] if x.exists()),
        default=0.0,
    )
    return sorted(dirs, key=lambda p: (when(p), p.name), reverse=True)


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
        return {r: core.keyed_route(s[0]) for r in routes if (s := codemap.shell_alias(con, core.norm_route(r)))}
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def _route_progress(cases, runs, shell, pre_blocked=frozenset()):
    """(routes still to finish, routes done), spelled as dispatch keys them. A route is unfinished when its run ended
    blocked or incomplete, ran on an older build than the newest run, or left a case BLOCKED or NOT_RUN. A case the
    user accepted as BLOCKED by precheck (`pre_blocked`, precheck.blocked_ids) is no open case, and a page whose only
    open cases they are is done: a default dispatch holds them back and refuses the page (#239). `shell` ({route:
    shell route}, _shell_routes): a module page's run file names the shell route it was opened at."""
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
    for _, r in runs:  # an --open-record run gives its list page's cases too, unless that page has a run of its own
        k = core.route_key(r.get("entry_route"))
        if k[0] and k not in run_status_by_route:
            run_status_by_route[k], run_build_by_route[k] = results.first_word(r.get("status")), r.get("build")
    # a module page's run file names its shell route with the module route's query (found by audit: /m/x?tab=2 was
    # looked up at /x, never found)
    at = lambda k: core.route_key(shell[k[0]] + (f"?{k[1]}" if k[1] else "")) if shell.get(k[0]) else ("", "")
    of = lambda by, k: by.get(k, by.get((k[0], ""), by.get(at(k), by.get((at(k)[0], "")))))
    now = results.now_build(runs)
    incomplete = []
    for k in routes_order:
        rcases = [c for c in cases if core.route_key(c.get("route")) == k]
        open_ = [c for c in rcases if c["status"] in ("BLOCKED", "NOT_RUN")]
        waiting = [c for c in open_ if workspace.flat(c.get("id")) not in pre_blocked]
        if (
            (of(run_status_by_route, k) in ("blocked", "incomplete") and not (open_ and not waiting))
            or results.older_build(of(run_build_by_route, k), now)  # a new build's re-run stopped before this page
            or waiting
        ):
            incomplete.append(k)
    spell = lambda k: k[0] + (f"?{k[1]}" if k[1] else "")
    completed = [spell(k) for k in routes_order if k not in incomplete]
    incomplete = [spell(k) for k in incomplete]
    return incomplete, completed


def _retest_lists(cases, trusted, case_build, builds):
    """(the cases a retest runs again, the passes it carries on as prior passes: this run's trusted ones)."""
    retest = [
        {
            "id": c["id"],
            "ticket": c.get("ticket") or "",
            "ac": c.get("ac") or "",
            "route": core.keyed_route(c.get("route")),  # the --route its --cases dispatch takes (qa-run, --retest)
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
            # keyed as a retest's: a drifted ticket's pass becomes one (found by the code audit: its query was dropped,
            # so the --cases dispatch of /index.php?page=zones's case was refused)
            "route": core.keyed_route(c.get("route")),
            "title": c.get("title") or "",
            "build": case_build.get(c["id"]) or (builds[-1] if builds else core.UNKNOWN),
        }
        for c in cases
        if trusted(c)
    ]
    return retest, passed


def _run_state(run_dir):
    """Per-route and per-case state of one run folder, or None if plan.json is missing/unreadable."""
    run_dir = Path(run_dir).resolve()
    if not run_folder.plan(run_dir).is_file():
        return None
    d = results.load_run(run_dir)
    plan, runs = d.plan, d.runs
    if not plan:
        return None
    tickets = [t["key"] for t in plan_file.tickets(plan)]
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
    pre_blocked = precheck.blocked_ids(run_dir)
    incomplete, completed = _route_progress(cases, runs, _shell_routes(sorted(routes - {""})), pre_blocked)
    trusted = results.pass_trust(cases, runs, tickets, d.unread)
    retest, passed = _retest_lists(cases, trusted, case_build, builds)
    zero_exec = (
        bool(runs)
        and all(c["status"] in ("BLOCKED", "NOT_RUN") for c in cases)
        and all(results.first_word(r.get("status")) == "blocked" for _, r in runs)
    )
    kind = plan_file.kind(plan)
    return {
        "run_dir": str(run_dir),
        "name": run_dir.name,
        "plan_file": str(run_folder.plan(run_dir)),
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


def qa_verdicts_by_key(qa_out, keys):
    """Each ticket key's state in its newest local run folder in `<project>/qa-out/` (results.ticket_state: `analysis`,
    `plan` or its Verdict, a word), the inbox's Last QA."""
    if not keys or not qa_out.is_dir():
        return {}
    dirs = plan_folders(qa_out)
    found = {}
    for p in dirs:
        named = plan_file.ticket_keys(p)  # its keys first: a folder of other tickets is never read whole (#181)
        if named and not any(k in keys and k not in found for k in named):
            continue
        d = results.load_run(p)
        tickets = plan_file.tickets(d.plan)
        matching = [t for t in tickets if plan_file.key(t) in keys and plan_file.key(t) not in found]
        if tickets and not matching:
            continue  # nothing here for the search: its results are never worked out
        fr = results.folder_results(p, d, judged=False)  # its verdicts alone
        if fr.lost in keys and fr.lost not in found:
            found[fr.lost] = results.ticket_state(fr, fr.lost)
        for t in matching:
            found[plan_file.key(t)] = results.ticket_state(fr, t["key"])
        if len(found) == len(keys):
            break
    return found


def case_in_plan(run_dir, cid):
    """The whole case object of TC id `cid` (steps, expected) from the run folder's plan.json, or None."""
    plan = plan_file.load(run_dir)
    return next((c for c in results.entries(plan, "cases") if str(c.get("id")) == str(cid)), None)


def drifted_retest(latest_run, drifted):
    """plan_find's `latest_run` with the passes of the `drifted` tickets (their Jira text changed since the plan's
    snapshot) moved from passed_cases to retest_cases, each with its whole plan case: they were checked against the old
    requirements. A new dict: plan_find's is left as it is."""
    keys = {k.upper() for k in drifted}
    moved = [c for c in latest_run["passed_cases"] if keys & set(results.ticket_keys(c.get("ticket")))]  # shared too
    whole = lambda c: {"case": x} if (x := case_in_plan(latest_run["run_dir"], c["id"])) else {}
    return {
        **latest_run,
        "passed_cases": [c for c in latest_run["passed_cases"] if c not in moved],
        "retest_cases": latest_run["retest_cases"] + [{**c, "status": "PASS", **whole(c)} for c in moved],
    }


def plan_find(project, keys=None, run_dir=None):
    """Find the newest reusable plan and/or latest ticket run for `keys`, or inspect a specific `--run` folder."""
    proj = workspace.project_dir(project)
    if run_dir is not None:
        target = run_folder.require_dir(
            workspace.resolve_run_dir(proj, run_dir, "plan-find"), "plan-find", need_data=False
        )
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
    mine = (
        workspace.unique_ticket_folder(qa_out, key, "plan-find") if key else None
    )  # qa-out/tickets/<KEY>-<slug>/, or a legacy one at the top
    # none: its one folder qa-inbox archived is the ticket's own (`qa-mem rundir` moves it back)
    archived = workspace.archive_folders_for(qa_out, key) if key and not mine else []
    said = {"archived_folder": str(archived[0].resolve())} if len(archived) == 1 else {}
    mine = mine or (archived[0] if said else None)
    st = _run_state(mine) if mine else None
    reusable_kind = lambda s: (
        s["kind"] in ("analysis", "plan") or (s["kind"] == "ticket" and (not s["has_runs"] or s["zero_executed"]))
    )
    if (
        st and st["has_runs"]
    ):  # the ticket's folder is its run, re-run in place; its plan is reusable as long as nothing ran
        return {"reusable_plan": st if reusable_kind(st) else None, "latest_run": st, **said}
    # no folder of its own (yet), or one nothing ran in (qa-plan, --review): an older dated or combined run, as before
    dirs = plan_folders(qa_out)
    reusable, latest = (st if st and reusable_kind(st) else None), None
    for p in dirs:
        if set(plan_file.ticket_keys(p) or ()) != want:  # neither reusable nor latest: never read whole (#181)
            continue
        other = _run_state(p)
        if not other:
            continue
        have = {k.strip().upper() for k in other["tickets"]}
        if reusable is None and have == want and reusable_kind(other):
            reusable = other
        # the newest older folder that tested exactly these tickets (0.37: a combined run is no ticket's latest run,
        # and no run is retested from another folder)
        if latest is None and other["kind"] == "ticket" and other["has_runs"] and want == have:
            latest = other
        if reusable and latest:
            break
    return {"reusable_plan": reusable, "latest_run": latest or st, **said}  # st: the ticket's own folder, if it has one


ROW_SECONDS = 300  # two page blockers are "in a row" when the second's dispatch follows the first's answer this soon


def block_scope(run):
    """What a BLOCKED run blocks: its block_scope, else read from its summary (the explorer's start reports the sign-in
    and browser failures in fixed words); anything else blocks just its page."""
    said = str(run.get("block_scope") or "").strip().lower()
    if said in run_folder.BLOCK_SCOPES:
        return said
    text = str(run.get("summary") or "").lower()
    # whole words (found by the code audit: `assigning` read as a sign-in blocker, so a page blocker ran qa-login)
    if re.search(r"session expired|qa-login|\bsso\b|\bsign-?in\b", text):
        return "session"
    if re.search(r"browser profile in use|can't start|browser tool failed|kill-all", text):
        return "browser"
    return "page"


def _sibling_states(run_dir):
    """The next-action files of the run folders beside run_dir: a ticket's in tickets/ and at qa-out's top alike (a
    row of blocked pages runs across both), an explore run's in runs/."""
    if run_dir.parent.name == "runs":
        return [f for d in run_dir.parent.iterdir() if (f := run_folder.next_action(d)).exists()]
    return [
        f for d in workspace.ticket_and_plan_dirs(core.qa_out_of(run_dir)) if (f := run_folder.next_action(d)).exists()
    ]


BATCH_LEASE_SECONDS = 1800  # how long teardown --no-index keeps a folder protected from mid-batch archiving


def batch_opened(run_dir: str | Path) -> float | None:
    """When `teardown --no-index` left `run_dir` between pages of a batch that nothing has ended since, or None."""
    na = results.load_json(run_folder.next_action(run_dir), [])
    if not isinstance(na, dict) or na.get("batch_open") is not True:
        return None
    at = na.get("at")
    return float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else None


def batch_active(run_dir: str | Path) -> bool:
    """Whether `run_dir` is between pages of an active batch (`teardown --no-index` ran recently and did not abort)."""
    at = batch_opened(run_dir)
    return at is not None and time.time() - at < BATCH_LEASE_SECONDS


def close_batch(run_dir: str | Path) -> None:
    """Clear any open mid-batch lease in `next-action.json` when a batch ends by hand or on report --handoff."""
    f = run_folder.next_action(run_dir)
    if not f.is_file() or f.is_symlink():
        return
    na = results.load_json(f, [])
    if isinstance(na, dict) and na.get("batch_open") is True:
        core.write(f, json.dumps({**na, "batch_open": False}) + "\n")


def next_action(run_dir, slug, *, batch_open: bool = False):
    """{action: continue | recover_sso | abort, block_scope, reason} for the coordinator after the explorer of the
    page's run file (this attempt's: run_folder.attempt): a page blocker doesn't stop the other routes (two in a row do: the app may be down), a sign-in
    blocker is recovered with qa-login (the skill does it once per batch), a browser one or a missing run file stops.
    The row of page blockers is counted from these calls (run_folder.next_action) and starts again after an abort, so
    a --resume of the same folder isn't stopped by the run files of the session that stopped."""
    f, state_file = run_folder.run_file(run_dir, slug), run_folder.next_action(run_dir)
    prev = results.load_json(state_file, [])
    prev = prev if isinstance(prev, dict) else {}
    mtime = results.mtime(f)
    again = (prev.get("slug"), prev.get("mtime")) == (slug, mtime)  # asked again about the same result
    streak = prev.get("before" if again else "streak")
    streak = streak if isinstance(streak, int) and not isinstance(streak, bool) else 0
    at = prev.get("at") if isinstance(prev.get("at"), (int, float)) else None
    others = at is not None and any(
        results.mtime(b) > at for b in run_folder.briefs(run_dir) if b != run_folder.brief(run_dir, slug)
    )
    began = results.mtime(run_folder.brief(run_dir, slug))
    if not again and (others or (prev.get("slug") == slug and prev.get("action") != "recover_sso")):
        streak = 0  # another route was dispatched and never answered, or this one runs again: a session stopped
    if not again and streak and at is not None and began - at >= ROW_SECONDS:
        streak = 0  # found by the code audit: a page blocked days ago made a later run's first blocked page the second
    if not again and not streak:
        # one folder per ticket: the ticket before may have ended on a page blocker
        # shortcut: "in a row" is an answer at most ROW_SECONDS before this dispatch; a run id per session would say it
        # only the newest answer before this dispatch counts, and only when no route of this folder was answered since:
        # a page that ran in between breaks the row
        last = {}
        for other in _sibling_states(Path(run_dir)):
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
            and 0 <= began - o_at < ROW_SECONDS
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
                    **({"batch_open": True} if batch_open and out["action"] != "abort" else {}),
                }
            )
            + "\n",
        )
        return out

    try:
        run = scrub.redact_json(run_folder.attempt(run_dir, slug))
    except RecursionError:  # nested past the stack: read as no run file
        run = None
    if not isinstance(run, dict):
        return answer({"action": "abort", "block_scope": "browser", "reason": "explorer ended without a run file"}, 0)
    if results.first_word(run.get("status")) != "blocked":
        return answer(
            {"action": "continue", "block_scope": None, "reason": f"{f.name} is {run.get('status') or '?'}"}, 0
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
