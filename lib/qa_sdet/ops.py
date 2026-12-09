"""Run folders, the run marker, `dispatch`, the call trace and `prune`."""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import stat
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import brief_format, bug_memory, codemap, core, plan_file, run_folder, scrub, session, subagents
from .run_folder import EXPLORER_SUBDIRS
from .workspace import (
    MARKER_HOURS,
    capture_dirs,
    is_live,
    live_marker,
    page_route,
    project_dir,
    read_marker,
    route_slug,
    ticket_folder_name,
)
from .workspace import archive_folders_for as _archive_folders_for
from .workspace import flat as _flat
from .workspace import qa_out_lock as _locked
from .workspace import read_text as _read_text
from .workspace import ticket_entries as _ticket_entries
from .workspace import ticket_key as _ticket_key
from .workspace import trace_lines as _trace_lines
from .workspace import trace_totals as _trace_totals

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from .brief import Order
    from .contracts import JsonObj, Marker

    LiveBrief = tuple[Path, str, brief_format.BriefHead]  # _live_brief's (run, slug, brief head)


# ---------- ticket keys, run folders, the run marker ----------


def make_rundir(project, label, day=None, plan=False):
    """<YYYY-MM-DD>-<label>[-n]/ with its data folder (run_folder.EXPLORER_SUBDIRS come with an explorer: dispatch); a fresh
    folder every run: a text plan's in <project>/qa-out, every other run's in qa-out/runs (both git-excluded)."""
    project = project_dir(project)
    root = core.ensure_qa_out(project) if plan else core.ensure_runs_dir(project)
    base = f"{day or datetime.now().strftime('%Y-%m-%d')}-{label}"  # noqa: DTZ005 - the user's local date (stored times use core.now(), UTC)
    for n in range(1, 1000):
        run = root / (base if n == 1 else f"{base}-{n}")
        try:
            run.mkdir(mode=0o700)
            break
        except FileExistsError:
            continue
    else:
        raise core.BadInput(f"too many run folders named {base}")
    run_folder.data(run).mkdir()
    core.git_exclude(project)  # qa-out, and the browser's captures in the project
    return run


def init_explore_plan(run, route, title, objective=None, targets=()):
    """The plan.json of an explore run (references/planning.md), unless it has one: kind explore, `title`, the
    charter as its `objective` when given, `created` now, env (the route's URL: a full URL as it is, else qaBaseUrl +
    the route, or qaBaseUrl; the config's browser), no ticket, case or question, its `targets` (the pages it explores:
    dispatch runs any other route of it as a spot-check, plan_lint.mode_of), and run approvals reviewed with
    nothing to approve (ADR 0007): its briefs say MAY CHANGE nothing, and an item the run adds for a page gates that
    page's dispatch until the user decides it (run-setup's Run approvals). No `may_change`: its lines name no page."""
    from . import approvals

    cfg = core.config()
    base = str(cfg.get("qaBaseUrl") or "").rstrip("/")
    url = (
        route if route and "://" in route else base + (("" if route.startswith("/") else "/") + route if route else "")
    )
    plan = {
        "kind": "explore",
        "title": title,
        **({"objective": objective} if objective else {}),
        "created": core.now(),
        "env": {"url": url, "browser": cfg.get("browser")},
        "tickets": [],
        "cases": [],
        "questions": [],
        "targets": list(targets),
        **approvals.skeleton(reviewed=True),  # nothing to decide: no change is asked yet
    }

    def fill(new: JsonObj) -> bool:
        new.update(plan)
        return True

    plan_file.edit(run, fill, new=True)  # one there already is never replaced


# ---------- a ticket's folder: qa-out/tickets/<KEY>-<slug> ----------


def _unsafe_subdir(run: Path) -> Path | None:
    """The first of a run folder's own folders (the explorer's, its data folder) that is a link or no folder: its files
    would go elsewhere. None when there is none."""
    subs = (*(run / s for s in EXPLORER_SUBDIRS), run_folder.data(run))
    return next((p for p in subs if p.is_symlink() or (p.exists() and not p.is_dir())), None)


def _own_folder(root: Path, key: str) -> Path | None:
    """The one folder of ticket `key` in qa-out (root): in tickets/, or an older one at qa-out's top; or None. Refused:
    a tickets/ or an entry of the ticket's names that is no real folder (a planted link must not take the run's
    files), or two folders (which holds the ticket's results is the user's call)."""
    tdir = root / core.TICKETS_DIR
    if os.path.lexists(tdir) and (tdir.is_symlink() or not tdir.is_dir()):
        raise core.BadInput(f"not a folder: {tdir} (move it away)")
    entries = _ticket_entries(root, key)
    if bad := next((p for p in entries if p.is_symlink() or not p.is_dir()), None):
        raise core.BadInput(f"not a folder: {bad} (move it away to test {key} here)")
    if len(entries) > 1:
        names = ", ".join(p.relative_to(root).as_posix() for p in entries)
        raise core.BadInput(
            f"several folders for {key} in {root}: {names} (keep one: merge the others into it or move them away, "
            "then run again)"
        )
    if entries and (bad := _unsafe_subdir(entries[0])):  # an earlier run's are kept; the explorer's come at dispatch
        raise core.BadInput(f"not a folder: {bad} (move it away to test {key} here)")
    return entries[0] if entries else None


def ticket_rundir(project: str | Path, key: str, title: object = None, rename: bool = False) -> Path:
    """<project>/qa-out/tickets/<KEY>-<slug>/ (ticket_folder_name; <KEY>/ without a title): one folder per ticket, made
    once and reused by every re-run (results stay in its run files). Its name stays when the title changes (pasted
    links and open tabs keep working) unless `rename`; a legacy <KEY>/ folder takes its slug once a title is given,
    and one at qa-out's top (from before tickets/) moves into tickets/, unless a run works in it now. A rename or move
    carries every reference with it (_rename_ticket_dir) and is said on stderr: stdout is the folder alone."""
    project = project_dir(project)
    root = core.ensure_qa_out(project)
    key = _ticket_key(key)
    name = ticket_folder_name(key, title)
    run = _own_folder(root, key)  # before tickets/ is made: a refused call leaves nothing behind
    if run is None:
        run = _restore_archived(project, root, key)
    if run is None:
        run = core.ensure_tickets_dir(project) / name
        try:
            run.mkdir(mode=0o700)
        except FileExistsError:  # made by another call since
            if run.is_symlink() or not run.is_dir():
                raise core.BadInput(f"not a folder: {run} (move it away to test {key} here)") from None
    else:
        new = name if name != key and (run.name == key or rename) else run.name
        moves = run.parent == root and not (
            new == run.name and run_folder.live_in(root, run)
        )  # not under a live explorer
        if moves or new != run.name:
            _refuse_live(root, run)  # before tickets/ is made
            old, was = run.relative_to(root).as_posix(), run.name
            run = _rename_ticket_dir(root, run, core.ensure_tickets_dir(project) / new)
            said = f"moved {old} -> {run.relative_to(root).as_posix()}" if moves else f"renamed {was} -> {new}"
            print(f"qa-mem rundir: {said}", file=sys.stderr)
    run_folder.data(run).mkdir(exist_ok=True)  # one the user removed comes back
    core.git_exclude(project)
    return run


def _restore_archived(project: str | Path, root: Path, key: str) -> Path | None:
    """The one folder of ticket `key` in qa-out/archive/ (qa-inbox set it aside), moved back into tickets/ with its
    references (_rename_ticket_dir), or None when it has none. Two are refused: which holds its results is the user's
    call (found by audit: a new folder was made beside the archived one)."""
    found = _archive_folders_for(root, key)
    if len(found) > 1:
        names = ", ".join(p.name for p in found)
        raise core.BadInput(
            f"several archived folders for {key} in {root / core.ARCHIVE_DIR}: {names} (keep one: merge the others "
            "into it or move them away, then run again)"
        )
    if not found:
        return None
    run = _rename_ticket_dir(root, found[0], core.ensure_tickets_dir(project) / found[0].name)
    print(
        f"qa-mem rundir: restored {core.ARCHIVE_DIR}/{found[0].name} -> {core.TICKETS_DIR}/{run.name}", file=sys.stderr
    )
    return run


def _refuse_live(root: Path, run: Path) -> None:
    """BadInput when a live run works in ticket folder `run`: it may not be renamed or moved now."""
    if run_folder.live_in(root, run):
        raise core.BadInput(
            f"cannot rename {run.name}: a run is active in it (let it finish, or stop it with "
            f"`qa-mem marker stop '{root.parent}'`)"
        )


def _rename_ticket_dir(root: Path, old: Path, new: Path, index: bool = True) -> Path:
    """Ticket folder `old` moved to `new` in qa-out (root; a folder at its top into tickets/ too), its references with
    it: REPORT.md (its filing commands name the folder's path) and, with `index`, qa-out/README.md, and the memory DB's
    paths. The
    brief and run files are never written: their mtimes decide what a re-dispatch runs. Refused while a run works in
    it, when it holds a link where a folder goes, or when `new` exists."""
    _refuse_live(root, old)
    if bad := _unsafe_subdir(old):
        raise core.BadInput(f"not a folder: {bad} (move it away, then run again)")
    with _locked(root):
        if os.path.lexists(new):
            raise core.BadInput(f"cannot rename {old.name} to {new.name}: {new} exists")
        if old.is_symlink() or not old.is_dir():
            raise core.BadInput(f"not a folder: {old}")
        os.rename(old, new)
    _follow_rename(root, new, index)
    _move_db_paths(old, new)
    return new


def _follow_rename(root: Path, new: Path, index: bool) -> None:
    """After a rename: the reports that show the folder's name or path are rendered again (the folder's REPORT.md and,
    with `index`, qa-out/README.md)."""
    from . import report

    if (new / "REPORT.md").is_file():
        report.write_report(new, index=index)
    elif index and (root / "README.md").is_file():
        _write_index(root)


def _write_index(root: Path) -> None:
    """qa-out/README.md rendered again, under qa-out's lock."""
    from . import report

    with _locked(root):
        core.write(root / "README.md", report.render_index(root))


def _move_db_paths(old: Path, new: Path) -> None:
    """The memory DB's paths under the moved folder (bug drafts, the run files that sighted a bug) moved with it."""
    bug_memory.move_paths(old, new)


def other_live_run(run: str | Path) -> str:
    """Why `run` may not start an explorer now: another live run marker (one younger than MARKER_HOURS, as the guard
    reads it) in its project's qa-out names another run folder, or none (`qa-mem marker start` by hand). "" when there is none, or
    it names `run` itself (a crashed explorer dispatched again)."""
    run = Path(run).resolve()
    m = live_marker(core.qa_out_of(run))
    other = Path(str(m["run_dir"])).resolve() if m and m.get("run_dir") else None
    if not m or other == run:
        return ""
    project = f"'{core.project_of(run)}'" if core.is_run_dir(run) else "<project>"
    slug = str(m.get("slug") or "")
    if (
        other
        and slug
        and (run_folder.attempt(other, slug, str(m.get("run_id") or "")) or {}).get("status") in run_folder.CLOSED
    ):
        # its explorer finished: only its teardown was skipped
        return (
            f"dispatch: the run in {other} (page {slug}) is closed but was never torn down: run `qa-mem teardown "
            f"'{core.project_of(other)}' '{other}' '{slug}'` (it writes its report and stops its marker), then dispatch "
            "again"
        )
    named = f"{other} (page {m.get('slug') or '?'})" if other else "a marker with no run folder (qa-mem marker start)"
    return (
        f"dispatch: another run is live: {named}. One explorer at a time: let it finish (its teardown stops its "
        f"marker), or stop it with `qa-mem marker stop {project}`; a marker older than {MARKER_HOURS} hours no "
        "longer counts"
    )


def marker_start(
    project: str | Path,
    faults: bool = False,
    t: float | None = None,
    run_dir: str | Path | None = None,
    slug: str | None = None,
    mode: str | None = None,
    run_id: str | None = None,
) -> Marker:
    """qa-out/.active for the guard, written atomically. run_dir and slug (from dispatch) name the explorer's run for the
    hooks. faults is the run's opt-in flag (route / network-state-set). mode is the run's (one of run_folder.MODE_NAMES). run_id is its brief's: the plugin log's events of the run name it. A run has no limit: it goes until the agent reaches its verdict."""
    t = time.time() if t is None else t
    root = core.ensure_qa_out(project_dir(project))
    data: Marker = {"expires": int(t + MARKER_HOURS * 3600), "faults": bool(faults)}
    if run_dir:
        data |= {"run_dir": str(run_dir), "slug": str(slug)}
    if mode:
        data["mode"] = mode
    if run_id:
        data["run_id"] = str(run_id)
    core.write(root / ".active", json.dumps(data) + "\n")
    return data


def _brief_slug(run, route, tag=""):
    """route_slug (plus -<tag>), made unique in the run: a route keeps the slug its brief already has (--resume); a
    different route with the same slug (/list?a=1, /list?a=2) gets -2, -3, …"""
    base, n = route_slug(route) + (f"-{tag}" if tag else ""), 1
    while True:
        slug = base if n == 1 else f"{base}-{n}"
        owner = run_folder.brief_fields(run, slug).route if run_folder.brief(run, slug).is_file() else None
        same = owner is not None and core.route_key(owner) == core.route_key(route)  # /zones/ is /zones: --resume
        if same or (owner is None and not run_folder.run_file(run, slug).exists()):
            return slug
        n += 1


def _plan_of_run(run: str | Path) -> tuple[Path, dict]:
    """(the run folder resolved, its plan.json): BadInput when it is no run folder or holds no plan."""
    run = run_folder.require_dir(Path(run).resolve(), "dispatch")
    plan, why = plan_file.read(run)  # not an assert: python -O would drop the check
    if not isinstance(plan, dict):
        raise core.BadInput(
            f"dispatch: {run_folder.plan(run)} is missing or not a JSON object ({why or type(plan).__name__})"
        )
    return run, plan


def _shell_route(con, route):
    """The shell route that shows module page `route`, its query and fragment kept (found by audit: the alias dropped
    `?day=3`); `route` itself when no shell route mounts it."""
    path, sep, rest = re.match(r"([^?#]*)([?#]?)(.*)", route).groups()  # type: ignore[union-attr]
    shell = codemap.shell_alias(con, core.norm_route(path))
    return shell[0] + sep + rest if shell else route


def _target_spellings(con, page, said, open_record):
    """The spellings of the dispatched page an exploration's `targets` may name it by (plan_lint.mode_of): the page and
    the route asked, the page alone for --open-record (found by audit: its list page, a target, made a secondary detail
    page explore), and the module route a shell route shows (found by audit: a target named so was refused)."""
    out = [said[0]] if open_record else list(said)
    module = codemap.module_bindings(con).get(core.norm_route(page))
    return out + ([module[1]] if module and module[1] else [])


def _tested_page(con, route, target_route, open_record):
    """(the page the explorer tests, a tag for its slug): the route itself, or with open_record the detail page it leads to
    (the one named, else the one memory knows; the tag is 'record' when it knows none)."""
    page, tag = route, ""  # the page the explorer tests: the route, or the detail page a list page leads to
    if target_route and not open_record:
        raise core.BadInput("dispatch: --target-route names the detail page --open-record opens")
    if target_route and not str(target_route).startswith(("/", "#")):
        raise core.BadInput(
            f"dispatch: --target-route must be a route path on the QA app (/incidents/:id), not {target_route!r}"
        )
    if open_record and target_route:
        # with its query (found by the code audit: a query-routed app's detail page lost it, and with it its cases)
        page = core.keyed_route(target_route)
    elif open_record:
        detail = con.execute(
            "SELECT to_route FROM transitions WHERE from_route=? AND (to_route LIKE '%/:id' OR to_route LIKE '%/:id/%') "
            "ORDER BY ts DESC LIMIT 1",
            (core.norm_route(route),),
        ).fetchone()
        page, tag = (detail[0], "") if detail else (route, "record")
    return page, tag


def _earlier_run(run, slug):
    """(the route's earlier run file or None, the day it was written, {case id: status} in it), once a copy an earlier
    dispatch left is merged back."""
    from . import results

    results.carry_prior(run, slug)  # an earlier dispatch's copy no stop hook or report merged (a crashed explorer)
    earlier = run_folder.load(run, slug)
    try:
        ran = datetime.fromtimestamp(run_folder.run_file(run, slug).stat().st_mtime, UTC).strftime("%Y-%m-%d")
    except OSError:
        earlier, ran = None, ""
    done = {_flat(c.get("id")): core.case_status(c.get("status")) for c in plan_file.entries(earlier or {}, "cases")}
    return earlier, ran, done


def _given_cases(case_ids, all_cases, earlier, run, cases, done):
    """(the cases this explorer runs, the ids of those it leaves alone): the ids asked for, every case, or on a re-run the
    ones without a PASS, FAIL or QUESTION yet, or with one kept from an earlier build (a new build's re-run stopped on
    this page). Cases already accepted as BLOCKED by precheck (`qa-mem precheck-block`) are held back on default
    dispatches so no explorer run is spent on them."""
    from . import precheck, results

    pre_blocked = precheck.blocked_ids(run)
    now = results.now_build(results.load_run(run).runs) if earlier is not None else None
    if case_ids is not None:
        have = [_flat(c.get("id")) for c in cases]
        if not case_ids or set(case_ids) - set(have):
            raise core.BadInput(
                f"dispatch: --cases {','.join(case_ids)}: give ids of this route's plan cases ({', '.join(have) or 'none'})"
            )
        given = [c for c in cases if _flat(c.get("id")) in case_ids]
    elif all_cases:
        given = cases
    elif earlier is None or (stale := results.stale_results(earlier, now))[0]:
        given = [c for c in cases if _flat(c.get("id")) not in pre_blocked]
    else:
        given = [
            c
            for c in cases
            if _flat(c.get("id")) not in pre_blocked
            and (done.get(cid := _flat(c.get("id"))) not in ("PASS", "FAIL", "QUESTION") or cid in stale[1])
        ]
    held = [_flat(c.get("id")) for c in cases if c not in given]
    return given, held


def dispatch(con: sqlite3.Connection, run: str | Path, route: str, order: Order | None = None) -> dict[str, object]:
    """_dispatch under qa-out's lock: the inbox moves ticket folders under it, and must not move this one between the
    live-run check and the marker that keeps it in place. Notices are written after the lock releases (plugin_log takes
    qa-out's lock too). First the run files not yet in memory are saved there, as teardown saves them: an explorer
    whose session died before its stop hook or teardown left its run file unread, and the attempt dispatched here
    starts a new one over it (carry_prior merges back its results alone, not its page knowledge). Nothing new: a
    stat of each file, no DB."""
    from . import ingest

    qa_out = core.qa_out_of(Path(run).resolve())
    ingest.ingest_pending(qa_out)  # before qa-out's lock: its notices take it; never raises
    notices: list[tuple[Path, str, int, int, str]] = []
    dropped_notices: list[tuple[Path, str, list[str], str]] = []
    # before the lock, as `qa-mem marker stop` runs: ending a batch logs its run's summary
    if _end_dead_batch(Path(run).resolve()) and not run_folder.is_precheck(order.mode if order else None):
        raise core.BadInput(
            f"dispatch: the last batch of pages in {run} never reached its end (its session stopped), so its "
            "approvals are pending again. Write them again as the user decided them in this session; when the user "
            "was not asked in this session, ask first (references/run-setup.md, Run approvals). Then dispatch"
        )  # a precheck asks for none: it goes on, with them pending
    with _locked(qa_out) if qa_out.is_dir() and not qa_out.is_symlink() else contextlib.nullcontext():
        out = _dispatch(con, run, route, order, notices, dropped_notices)
    for args in notices:
        _held_notice(*args)
    for dargs in dropped_notices:
        _dropped_scope_notice(*dargs)
    return out


def _end_dead_batch(run: Path) -> bool:
    """Whether a batch of pages that never reached its end left approvals decided in `run`: they are pending again
    (ADR 0007: a session that stopped mid-batch ran none of the batch's ends). Such a batch is ended here as `qa-mem
    marker stop` ends one by hand: the run an expired marker names (the session stopped with its explorer; another
    folder's too, before this dispatch takes the marker over), and a batch `teardown --no-index` left open in `run`
    longer ago than a marker lives (it stopped between two pages)."""
    from . import approvals, runstate

    project = core.project_of(run)
    if project is None:  # no run folder: dispatch says so itself
        return False
    asked = False
    m = read_marker(core.qa_out_of(run))
    if m is not None and not is_live(m):
        ended = marker_stop(project, reset=True)
        asked = ended is not None and ended.resolve() == run
    left = runstate.batch_opened(run)
    if left is not None and time.time() - left >= MARKER_HOURS * 3600:
        runstate.close_batch(run)
        asked = approvals.reset_run_approvals(run) or asked
    return asked


def _dispatch(
    con: sqlite3.Connection,
    run: str | Path,
    route: str,
    order: Order | None,
    notices: list[tuple[Path, str, int, int, str]] | None = None,
    dropped_notices: list[tuple[Path, str, list[str], str]] | None = None,
) -> dict[str, object]:
    """One explorer's setup: starts the run marker, picks the route's slug, writes its brief (run_folder.brief: target,
    run_id, flags, config, card, the cases it gives and their tickets' AC and test data, the project's qa-rules.md, the
    charter, known Jira bugs; scrubbed) and returns {slug, target, brief, mode, case_count (given), held, agent,
    prompt}, and `warnings`, the plan lint's approval warnings for the given cases, when it has any. Which
    cases: case_ids exactly,
    all_cases every one; else, on a re-run, those the route's run file doesn't show as PASS, FAIL or QUESTION, or all
    when that file can't be read, ended BLOCKED (its PASS is not trusted) or is from an earlier build than the folder's
    newest run (a new build's re-run stopped before this page). An earlier run file is saved with the ids
    given as its prior copy (run_folder.prior): results.carry_prior merges it into what the explorer writes; the given
    cases' earlier images are moved aside (results.set_aside_evidence). The earlier explorer's browser files
    (run_folder.browser_files) go: a new browser numbers its requests from 1 again. open_record: the explorer starts
    on the list page `route` and tests the detail page it leads to, so its brief, cases, card and slug are that detail
    page's (the list page's own brief and run file stay); without a known detail page the slug is
    `<route>-record`. target_route names that
    detail page exactly (a list page may lead to several, or to one through another detail page)."""
    from . import brief as briefs  # its card, code map and gaps reads cost a call that dispatches nothing
    from . import plan_lint, precheck, results

    order = order or briefs.Order()
    run, plan = _plan_of_run(run)
    agent = subagents.agent_payload("qa-explorer", core.config())  # a config that can't run it: nothing starts
    if why := other_live_run(run):  # marker_start below would take over that run's marker
        raise core.BadInput(why)
    cfg, hosts = session.qa_config("dispatch")
    base = str(cfg.get("qaBaseUrl") or "").rstrip("/")
    asked = route
    if "://" not in route and not order.open_record and re.search(r"/:id(?![\w-])", core.norm_route(route)):
        raise core.BadInput(f"dispatch: {route!r} names no record; open one from its list page with --open-record")
    if "://" not in route:  # a module page is opened at the shell route that shows it
        route = _shell_route(con, route)
    target = route if "://" in route else base + ("" if route.startswith("/") else "/") + route  # 'form' is '/form'
    if not core.url_allowed(target, hosts):
        raise core.BadInput(f"dispatch: {target!r} must be an http(s) URL in allowedHosts ({sorted(hosts)})")
    page, tag = _tested_page(con, route, order.target_route, order.open_record)
    # the plan is read scrubbed (`?session_id=[REDACTED]`): the route asked is matched as the scrub spells it
    said = [scrub.redact(r) for r in (page, asked)]
    spellings = _target_spellings(con, page, said, order.open_record)
    mode = order.mode or plan_lint.mode_of(plan, spellings)
    # every spelling of the page the plan may name it by (a shell route's module route too): its cases, approvals and
    # impact entries (found by audit: dispatched at /ops/zones, a plan's /zones got none of them)
    aliases = tuple(dict.fromkeys([*said, *spellings]))
    keys = {core.route_key(r) for r in aliases}
    if run_folder.is_precheck(mode):
        slug = _brief_slug(run, page, f"{tag}-precheck" if tag else "precheck")
        used = [x for x in (brief_format.head(_read_text(run_folder.brief(run, slug))).run_id,) if x]
        job = briefs.Job(
            con=con,
            cfg=cfg,
            plan=plan,
            run=run,
            order=order,
            mode="precheck",
            page=page,
            routes=aliases,
            target=target,
            slug=slug,
            used=used,
            run_id=_run_id("precheck", slug, used, run),
            earlier=None,
            done={},
            given=[],
            held=[],
        )
        return _dispatch_precheck(job, asked, agent)
    cases = [c for c in plan_file.entries(plan, "cases") if core.route_key(c.get("route")) in keys]
    run_mode = run_folder.mode(mode)
    if run_mode and not run_mode.open_ended and not run_mode.ticketed and not cases:  # it has no charter but its cases
        why = "" if order.mode else f" (it is not a target of this exploration: {', '.join(plan_file.targets(plan))})"
        hint = (
            ", or name the detail page it opens with --target-route"
            if order.open_record and not order.target_route
            else ""
        )
        raise core.BadInput(
            f"dispatch: {asked} runs as a spot-check{why}, which runs only the plan's cases on its route, and "
            f"plan.json has none there: add one for the traced component it checks{hint}, or dispatch it with "
            "--mode explore"
        )
    slug = _brief_slug(run, page, tag)
    earlier, ran, done = _earlier_run(run, slug)
    given, held = _given_cases(order.case_ids, order.all_cases, earlier, run, cases, done)
    if cases and not given and held and set(held) <= precheck.blocked_ids(run):
        raise core.BadInput(
            f"dispatch: every case on {asked} is already recorded BLOCKED by precheck ({', '.join(held)}); "
            "skip this route, or pass --cases / --all to run them anyway"
        )
    if run_mode and not run_mode.open_ended and not run_mode.ticketed and not given:  # found by audit: it ran none
        raise core.BadInput(
            f"dispatch: {asked} runs as a spot-check, and every plan case on {asked} already has a result "
            f"({', '.join(held)}): give the ones to run again with --cases, or every one with --all"
        )
    # ADR 0013: before anything is written; a needed approval blocks only the dispatch that gives its cases
    given_ids = [_flat(c.get("id")) for c in given]
    plan_lint.gate(plan, run, mode, given_ids, aliases)
    from . import approvals, safety_rules, workspace

    rules_text = workspace.read_rules(core.project_of(run))
    dropped = approvals.for_cases(plan, given_ids, aliases, rules=safety_rules.parse(rules_text)).dropped
    # what the gate lets through but the plan lint still names for these cases (a write no approval names, a rule's
    # kind, a conditional step, or unbacked stop conditions in --focus): never a refusal
    warnings = [i.text for i in plan_lint.approval_warnings(plan, run, given_ids) if not i.refuses]
    warnings += plan_lint.focus_warnings(order.focus, rules_text)
    brief = run_folder.brief(run, slug)
    said = _read_text(brief)  # the earlier dispatch's: its head names the run id it used, its card's text none
    used = [x for x in (brief_format.head(said).run_id, _flat((earlier or {}).get("run_id"))) if x]
    job = briefs.Job(
        con=con,
        cfg=cfg,
        plan=plan,
        run=run,
        order=order,
        mode=mode,
        page=page,
        routes=aliases,
        target=target,
        slug=slug,
        used=used,
        run_id=_run_id(mode, slug, used, run),
        earlier=earlier,
        done=done,
        given=given,
        held=held,
    )
    out = briefs.lines(job)
    for sub in EXPLORER_SUBDIRS:  # what the explorer writes into; the teardown drops the ones it left empty
        (run / sub).mkdir(exist_ok=True)
    results.set_aside_evidence(run, given_ids)
    if earlier:  # outside the run files, which the loaders glob; the guard keeps the explorer from writing it
        prior = {"given": given_ids, "ran": ran, "run": earlier}
        if run_folder.is_attempt(run, slug, earlier):  # what the brief its run file was written under approved: asked
            prior["may_change"] = brief_format.may_change(said)  # anew at every run, carry_prior keeps it
        core.write(run_folder.prior(run, slug), json.dumps(prior, ensure_ascii=False) + "\n")
    for f in run_folder.browser_files(run, slug):  # a route dispatched again (not one refused above): the earlier
        f.unlink(missing_ok=True)  # browser is closed
    core.write(brief, scrub.redact("\n".join(out)) + "\n")
    if held:
        if notices is not None:
            notices.append((run, slug, len(given), len(held), job.run_id))
        else:
            _held_notice(run, slug, len(given), len(held), job.run_id)
    if dropped:
        if dropped_notices is not None:
            dropped_notices.append((run, slug, [i.id for i in dropped], job.run_id))
        else:
            _dropped_scope_notice(run, slug, [i.id for i in dropped], job.run_id)
    marker_start(core.qa_out_of(run).parent, order.faults, run_dir=run, slug=slug, mode=mode, run_id=job.run_id)
    return (
        {
            "slug": slug,
            "target": target,
            "brief": str(brief),
            "mode": mode,
            "case_count": len(given),
            "held": len(held),
            "agent": agent,  # the Agent call's subagent_type, model and effort (null: leave it to the platform)
            # the explorer's prompt, as it is: what its first turn reads and opens, at once (the stop hook reads `brief=`)
            "prompt": f"brief={brief}\nmode={mode}\nrefs={briefs.REFS}\ntarget={target}",
        }
        | ({"warnings": warnings} if warnings else {})
        | ({"auto_dropped_approvals": [i.id for i in dropped]} if dropped else {})
    )


def _dispatch_precheck(job, asked, agent):
    """Read-only precheck pass (`--mode precheck`): runs before approvals, writes no run-*.json, never resets
    approvals, and dispatches only the route's declared `live_checks`."""
    from . import brief as briefs
    from . import precheck

    checks = [
        c for c in precheck.plan_checks(job.plan, case_ids=job.order.case_ids, routes=job.routes) if not c.malformed
    ]
    if not checks:
        raise core.BadInput(f"dispatch: {asked} has no valid `live_checks` in plan.json to run in precheck mode")
    owner_ids = {c.case_id for c in checks}
    given = [c for c in plan_file.entries(job.plan, "cases") if _flat(c.get("id")) in owner_ids]
    job = core.replace(job, given=given, live_checks=checks)
    brief = run_folder.brief(job.run, job.slug)
    out = briefs.lines(job)
    (job.run / "scratch").mkdir(exist_ok=True)
    core.write(brief, scrub.redact("\n".join(out)) + "\n")
    marker_start(
        core.qa_out_of(job.run).parent, False, run_dir=job.run, slug=job.slug, mode="precheck", run_id=job.run_id
    )
    return {
        "slug": job.slug,
        "target": job.target,
        "brief": str(brief),
        "mode": "precheck",
        "check_count": len(checks),
        "case_count": len(given),
        "held": 0,
        "agent": agent,
        "prompt": f"brief={brief}\nmode=precheck\nrefs={briefs.REFS}\ntarget={job.target}",
    }


def _run_id(mode, slug, used, run):
    """<mode>-<slug>-<folder>-<UTC yyyymmdd-hhmm>, new for each dispatch: memory keys a run's bug sightings by run id
    and file, so a re-run under the earlier id un-lists the bugs that attempt found, and its `runs` row by run id, so
    one run folder's would replace another's. <folder> is 6 hex digits of the run folder's real path (found by audit:
    two explorations of one route dispatched in one minute shared an id). The time stays last, as
    results.dispatched_at reads it. When an id `used` by this slug's brief or run file has the same minute, the seconds
    are added, and then a counter past the highest one used."""
    import hashlib

    now = time.gmtime()
    folder = hashlib.sha1(os.fsencode(os.path.realpath(run)), usedforsecurity=False).hexdigest()[:6]
    rid = f"{mode}-{slug}-{folder}-{time.strftime('%Y%m%d-%H%M', now)}"
    if not any(u.startswith(rid) for u in used):
        return rid
    rid += time.strftime("%S", now)
    same = [re.fullmatch(re.escape(rid) + r"(?:-(\d+))?", u) for u in used]
    n = max((int(m.group(1) or 1) for m in same if m), default=0)
    return f"{rid}-{n + 1}" if n else rid


def _held_notice(run, slug, given, held, run_id):
    """A `cases_held` notice: a re-run that kept earlier results and gave fewer cases shows in the plugin log."""
    try:
        from . import plugin_log

        fields = {"kind": "cases_held", "run": run.name, "slug": slug, "run_id": run_id, "given": given, "held": held}
        plugin_log.append_event(run, "notice", fields)  # the log of the qa-out the run is in
    except Exception:  # noqa: BLE001, S110 - a notice must never break the dispatch
        pass


def _dropped_scope_notice(run, slug, items, run_id):
    """A `target_scope_auto_dropped` notice: legacy read-only `target_scope` approvals auto-dropped at dispatch."""
    try:
        from . import plugin_log

        fields = {
            "kind": "target_scope_auto_dropped",
            "run": run.name,
            "slug": slug,
            "run_id": run_id,
            "items": items,
        }
        plugin_log.append_event(run, "notice", fields)
    except Exception:  # noqa: BLE001, S110 - a notice must never break the dispatch
        pass


def _keep_trace(rdir, slug, lines):
    """Append this run's lines to the page's call trace (run_folder.trace; a resumed route keeps its earlier ones), never
    through a link. Best effort. A line's `s` keeps its verb only: the first argument after it can be a word of page
    text or a typed value."""
    data = run_folder.data(rdir)
    verb = lambda r: {**r, "s": str(r["s"]).split(" ", 1)[0]} if r.get("s") else r
    if not lines or not run_folder.is_slug(slug) or data.is_symlink() or not data.is_dir():
        return  # the slug names a file in the data folder: never a path
    try:
        fd = os.open(
            run_folder.trace(rdir, slug), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600
        )
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            if stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                fh.write("".join(json.dumps(verb(r), separators=(",", ":")) + "\n" for _, r in lines))
    except OSError:
        pass


def _holds(root, run, slug, run_id):
    """How many holds the guard logged in this run (hooks/guard_log.log_hold names the live run): by its run id, else
    (a marker without one) by its folder and page."""
    from . import plugin_log

    mine = lambda e: str(e.get("run_id") or "") == run_id and (run_id or (e.get("run"), e.get("slug")) == (run, slug))
    return sum(1 for _, e in plugin_log.read_events(root)[0] if e.get("type") == "hold" and mine(e))


def _log_run_summary(root, run, lines):
    """Emit a 1-line run_summary event to <root>/plugin-log.jsonl before marker_stop clears .active/.active.progress."""
    try:
        if run is None:
            return
        rdir, slug, started = run.run, run.slug, run.started
        recs = [r for _, r in lines]
        fields = {
            "run": rdir.name,
            "slug": slug,
            "turns": sum(1 for r in recs if r.get("t") not in ("n", "q", "img")),  # results: no nudge, request, image
            "duration_s": max(0, int(time.time() - started)) if started > 0 else 0,
            "holds": _holds(root, rdir.name, slug, run.run_id),
            **_trace_totals(recs),
        }
        doc = run_folder.attempt(rdir, slug, run.run_id)
        if run_id := run.run_id or str((doc or {}).get("run_id") or ""):
            fields["run_id"] = run_id
        if run_folder.is_precheck(run.marker.get("mode") or run_folder.brief_fields(rdir, slug).mode):
            from . import precheck

            pdoc = precheck.attempt_doc(rdir, slug)  # an earlier attempt's block is not this one's (#250)
            fields |= {
                "mode": "precheck",
                "route": core.norm_route(run_folder.brief_fields(rdir, slug).route),
                "status": "BLOCKED" if pdoc.status == "blocked" else "COMPLETED",
                "block_scope": pdoc.block_scope,
                "build_known": core.norm_build(pdoc.build) != core.UNKNOWN,
                "bugs_found": 0,
                "audit_issues": 0,
                "missing_run_file": False,
            }
        elif doc is None:
            fields |= {
                "status": "MISSING",
                "missing_run_file": True,
                "build_known": False,
                "bugs_found": 0,
                "audit_issues": 0,
            }
        else:
            statuses = [core.case_status(c.get("status")) for c in (doc.get("cases") or []) if isinstance(c, dict)]
            bugs = b if isinstance(b := doc.get("bugs"), list) else []
            audit_n = 0
            if bugs:
                from . import audit, results

                loaded = results.FolderRead(
                    plan=plan_file.load(rdir),
                    runs=[(run_folder.run_file(rdir, slug).name, doc)],
                    warnings=[],
                    unread=[],
                )
                audit_n = sum(len(v) for v in audit.audit_bugs(rdir, loaded=loaded).values())
            fields |= {
                "mode": doc.get("mode") or "",
                "route": core.norm_route(doc.get("target") or ""),
                "status": doc.get("status") or "UNKNOWN",
                "stop_reason": doc.get("stop_reason") or "",
                "block_scope": doc.get("block_scope") or "",
                "build_known": core.norm_build(doc.get("build")) != core.UNKNOWN,
                "bugs_found": len(bugs),
                "audit_issues": audit_n,
                "missing_run_file": False,
                "cases": {k.lower(): statuses.count(k) for k in core.CASE_STATUSES},
            }
        from . import plugin_log

        plugin_log.append_event(root, "run_summary", fields)
    except Exception:  # noqa: BLE001, S110 - summary logging is best effort
        pass


def marker_stop(project: str | Path, reset: bool = False) -> Path | None:
    """The run marker removed, the run it names keeping its call trace and summary. `reset` (`qa-mem marker stop`, a
    batch ended by hand): that run's approvals go back to pending (approvals.reset_run_approvals), and its folder is
    returned when any did; None otherwise."""
    from . import approvals

    root = core.qa_out_of(project_dir(project))
    run = run_folder.named_run(root)
    lines = _trace_lines(root, run.marker.get("expires")) if run else []
    _log_run_summary(root, run, lines)
    if run:
        _keep_trace(run.run, run.slug, lines)
    for name in (".active", ".active.progress"):
        (root / name).unlink(missing_ok=True)
    if reset and run and run.run.is_dir():
        from . import runstate

        runstate.close_batch(run.run)
        return run.run if approvals.reset_run_approvals(run.run) else None
    return None


def _remove_tree(top):
    """Remove the folder `top` and all in it, bottom-up, never through a link (a link inside is removed itself; `top`
    a link: left alone). Returns how many regular files went."""
    n = 0
    try:
        if not stat.S_ISDIR(os.lstat(top).st_mode):
            return 0
    except OSError:
        return 0
    for dirpath, dirs, files in os.walk(top, topdown=False):
        for name in files + [d for d in dirs if os.path.islink(os.path.join(dirpath, d))]:
            f = os.path.join(dirpath, name)
            try:
                regular = stat.S_ISREG(os.lstat(f).st_mode)
                os.unlink(f)
                n += regular
            except OSError:
                continue
        try:
            os.rmdir(dirpath)
        except OSError:
            pass
    return n


def prune(project, days=7, t=None, run=None):
    """Delete page snapshots older than `days` (regular files only; links are never followed): the .playwright-cli/
    folder of the project, of qa-out/ and of each run folder. With a run folder also that
    run's temp files: its page snapshots, map images and evidence/ dot-temp files (run_folder.temp_files), its scratch/ and .playwright-cli/ folders and qa-out's
    (removed whole: qa-out keeps a ticket's results only), and the snapshots taken since the run began (its newest
    brief: the dispatch of the explorer it tears down; without one its oldest file); its bugs/, evidence/ and repro/
    when left empty (an empty bugs/ reads as "bugs were found"). Evidence, bug drafts, repro specs, the JSON files and
    REPORT.md stay. A .playwright-cli/ folder left empty goes too. Returns the count of files."""
    cutoff, n, since = (time.time() if t is None else t) - days * 86400, 0, None
    if run is not None:
        stamps, briefs = [], []
        for d, _, fs in os.walk(run):
            for fn in fs:
                try:
                    stamps.append(os.lstat(os.path.join(d, fn)).st_mtime)
                except OSError:
                    continue
        for b in [] if run_folder.data(run).is_symlink() else run_folder.briefs(run):
            try:
                if stat.S_ISREG((st := b.lstat()).st_mode):
                    briefs.append(st.st_mtime)
            except OSError:
                continue
        if briefs:  # a ticket's folder is reused, its oldest file is its first run's: this run began at its dispatch
            since = max(briefs)
        elif stamps:
            since = min(stamps)
        else:
            try:
                since = os.lstat(run).st_mtime
            except OSError:
                since = None
        for f in run_folder.temp_files(run):
            try:
                if stat.S_ISREG(f.lstat().st_mode):
                    f.unlink()
                    n += 1
            except OSError:
                continue
        for top in (Path(run) / "scratch", Path(run) / ".playwright-cli", Path(project) / "qa-out" / ".playwright-cli"):
            n += _remove_tree(top)
        for sub in EXPLORER_SUBDIRS:
            try:
                os.rmdir(Path(run) / sub)  # only an empty folder goes, never a link
            except OSError:
                continue
    for top in capture_dirs(project):
        for dirpath, _, files in os.walk(top):
            for fn in files:
                f = Path(dirpath) / fn
                try:
                    st = f.lstat()
                    if stat.S_ISREG(st.st_mode) and (
                        st.st_mtime < cutoff or (since is not None and st.st_mtime >= since)
                    ):
                        f.unlink()
                        n += 1
                except OSError:
                    continue
        # the folders it emptied go, deepest first (a folder's sub-folders before it)
        for dirpath in sorted((d for d, _, _ in os.walk(top)), key=lambda d: -d.count(os.sep)):
            try:
                os.rmdir(dirpath)  # only an empty one (os.walk never enters a link; a link is no folder to rmdir)
            except OSError:
                continue
    return n


# ---------- page-start: the explorer's start, with the page's first probes and its record in the run file ----------
def page_start(url):
    """The explorer's start in one call: open the `qa` session at `url` in the signed-in profile, check the sign-in, read
    the build, then look for broken output (`probe broken`, its frames too) and, in explore mode, map the page's states
    and links (`probe map`) into the run file. A section's URL (core.section_of) opens its host page, maps nothing,
    and `section` says how to reach it: {route, group, titles}. Prints one JSON line: {status: ok, build, url, broken, map} with the
    browser left open (exit 0), or {status: blocked, block_scope: browser|session|page, reason} (exit 1; a sign-in page
    closes the browser, an HTTP error page leaves it open for the explorer's finish)."""
    from . import probe  # here: only page-start loads it

    cfg, hosts = session.qa_config("page-start")
    if not core.url_allowed(url, hosts):
        raise core.BadInput(f"page-start: {url!r} must be an http(s) URL in allowedHosts ({sorted(hosts)})")
    section = core.section_of(page_route(url))  # its `#/section/...` part is a key, not an address (ADR 0015)
    live = _live_brief(url)
    # a section opens on its host page, whose states and links are the host's, not the section's: no map
    # an --open-record run starts on its list page: that page's states and links are not the detail page's either
    here = live and _keyed_page(live[2].route) == _keyed_page(url)  # a query-routed app's pages share a path (#222)
    explore = live if live and here and (m := run_folder.mode(live[2].mode)) and m.open_ended and not section else None
    looks = [probe.look(probe.BROKEN_JS), *([probe.MAP_LOOK] if explore else [])]
    started, parsed = session.start_page(cfg, hosts, url.partition("#")[0] if section else url, looks=looks)
    mapped: dict = {}
    if started["status"] == "ok":
        if section:
            started["section"] = {"route": section.route, "group": section.group, "titles": section.titles}
        mapped = _start_probes(cfg, hosts, started, explore, parsed.get("looks"))
        if started.get("probe_failed"):
            session.notice("probe_failed", {"detail": started["probe_failed"]})
    if live and (f := _record_start(live, started, mapped)):
        started["recorded"] = f
    print(json.dumps(started))
    return 0 if started["status"] == "ok" else 1


def _keyed_page(r: object) -> tuple[str, str]:
    """A route or a page URL as dispatch keys a page (core.keyed_route): its memory route (page_route) and its query,
    so /index.php?page=incidents and ?page=incident are two pages."""
    return page_route(r), core.route_key(r)[1]


def _live_brief(url: str) -> LiveBrief | None:
    """(run, slug, brief fields) of the page the live run marker names, when its brief targets url; else None."""

    found = run_folder.live_run()
    if not found:
        return None
    run, slug = found.run, found.slug
    fields = run_folder.brief_fields(run, slug)
    # dispatch wrote the brief scrubbed: a target holding a secret (`?token=…`) is its redacted spelling there
    if fields.target not in (url, scrub.redact(url)) or run_folder.mode(fields.mode) is None:
        return None
    return run, slug, fields


def _start_probes(cfg, hosts, started, explore: LiveBrief | None, looks):
    """The page's first look, added to `started`: `broken` (probe broken's hits, the explorer's step 5 first check), and
    with `explore` (an explore run's live brief) `map`: the states and same-host links probe map found, as the run-file
    fragment returned (states unvisited, links as transitions). `looks`: what start_code read of them (a probe it
    didn't read, on a page that went on to another allowed host, runs now). A probe that fails leaves the start as it
    is: it finds leads, it judges nothing."""
    from . import probe  # here: only page-start loads it

    looks = looks if isinstance(looks, list) else []
    res, problem = probe.broken_result(looks[0]) if looks else probe.page_probe("broken")
    started["broken"] = res["hits"] if res else []
    if problem or (res or {}).get("notes"):
        started["probe_failed"] = problem or "; ".join(res["notes"])
    if not explore:
        return {}
    res, problem = probe.map_result(looks[1], hosts) if len(looks) > 1 else probe.page_probe("map")
    if res is None:
        started["probe_failed"] = "; ".join(x for x in (started.get("probe_failed"), problem) if x)
        return {}
    states = [{"key": f"{k}: {t}", "kind": k, "trigger": t, "status": "unvisited"} for k, t in res["states"]]
    links = probe.map_transitions(res["links"], cfg.get("qaBaseUrl"), hosts, explore[2].route)
    started["map"] = {"states": [x["key"] for x in states][:15], "links": len(links)}
    return {"states": states, "transitions": links}


def _record_start(live: LiveBrief, started, mapped):
    """What page-start found, recorded in the run file of the page the live run marker names (live: _live_brief): a
    blocker (status BLOCKED, block_scope, the reason as summary: its explorer only closes the run, `qa-mem finish
    --close`), or the build of a page that opened (the explorer's step 3 was a turn to copy it) with the states and links
    an explore run's page-start mapped (one the run file has already keeps its own entry). Found in review: the reason
    pasted into a quoted JSON fragment or argument (`can't start`) broke the shell. The run file's name, or "" (none)."""
    from . import runfile  # here: only page-start loads it

    run, slug, fields = live
    if run_folder.is_precheck(fields.mode):
        from . import precheck

        try:
            return precheck.record_start(run, slug, fields.run_id, started)
        except core.BadInput as e:
            session.notice("start_record_failed", {"detail": str(e)})
            return ""
    if started["status"] != "blocked":
        fragment = {"build": started.get("build") or core.UNKNOWN}
        have = run_folder.attempt(run, slug, fields.run_id) or {}  # an earlier attempt's file is not merged
        pages = have.get("pages")
        pages = pages if isinstance(pages, list) else []
        page = next(
            (p for p in pages if isinstance(p, dict) and _keyed_page(p.get("route")) == _keyed_page(fields.route)),
            {},
        )
        for key, field, norm in (("states", "key", str), ("transitions", "to", core.norm_route)):
            known = {norm(x.get(field)) for x in page.get(key) or [] if isinstance(x, dict)}
            if new := [x for x in mapped.get(key) or [] if norm(x[field]) not in known]:
                fragment[key] = new
    else:
        fragment = {"status": "BLOCKED", "block_scope": started["block_scope"], "summary": started["reason"]}
    try:
        runfile.merge(run, slug, json.dumps(fragment))
    except core.BadInput as e:
        session.notice("start_record_failed", {"detail": str(e)})
        return ""
    return run_folder.run_file(run, slug).name


def teardown(project: str | Path, run_dir: str | Path, slug: str, index: bool = True) -> int:
    """`qa-mem teardown <project> <run-folder> <slug> [--no-index]`: the coordinator's one call after each explorer. Its
    run's end (audit.at_teardown): an explorer that ended without `qa-mem finish --close` (its run file missing or
    INCOMPLETE) gets its browser signals saved and its browser closed (its run file is left as it is); then the run
    marker stops, the report is written in one pass (with at_teardown's triage of the page's signals), the run's files
    not yet in memory are saved there (no main-session Stop hook does it: an explorer that ended without its own stop,
    and the signals saved here), the run's snapshots and temp files are pruned, and next-action says what comes next.
    A finished explorer's
    browser stays open, warm with its sign-in, for the next page's or the next run's page-start; it is closed only
    after an explorer that never finished or a dead sign-in (next-action `recover_sso`). `--no-index` skips
    qa-out/README.md. Prints REPORT.md's digest (report.report_digest), the
    handoff's (report.handoff_digest: the changes made in the app, What to do, validation warnings), the path, the prune count
    and a last line `next-action: <json>`."""
    from . import approvals, audit, ingest, report, runstate, session  # audit, report and runstate sit below

    run = run_folder.require_dir(run_dir, "teardown")
    if not run_folder.is_slug(slug):
        raise core.BadInput(f"teardown: {slug!r} is no slug (dispatch printed it)")
    proj = project_dir(project)
    resolved = run.resolve()
    for qa_out in dict.fromkeys((core.qa_out_of(proj), core.qa_out_of(resolved))):
        if (m := live_marker(qa_out)) is None:
            continue
        live_dir = Path(str(m["run_dir"])).resolve() if m.get("run_dir") else None
        live_slug = str(m.get("slug") or "")
        if live_dir != resolved or live_slug != slug:
            named = (
                f"{live_dir} (page {live_slug or '?'})"
                if live_dir
                else "a marker with no run folder (qa-mem marker start)"
            )
            raise core.BadInput(
                f"teardown: another run is live: {named}; cannot tear down {run} (page {slug}) while it runs "
                f"(tear down the live run, or stop its marker with `qa-mem marker stop '{proj}'`)"
            )
    if run_folder.is_precheck(run_folder.brief_fields(run, slug).mode):
        return _teardown_precheck(proj, run, slug)
    owed, closed = audit.at_teardown(run, slug)  # an explorer that never closed its run: its signals saved
    marker_stop(project)
    path, handoff = report.write_report_with_handoff(run, index=index, known=owed.known)  # its triage taken
    ingest.ingest_pending(run, known=owed.known)  # after the report, which reads the run once; never raises
    pruned = prune(project, run=run)
    nxt = runstate.next_action(run, slug, batch_open=not index)
    if index or nxt.get("action") == "abort":  # the batch ended: its approvals are the next run's to ask (ADR 0007)
        approvals.reset_run_approvals(run)
    if not closed and nxt.get("action") == "recover_sso":  # a dead sign-in: qa-login starts from a closed browser
        closed = session.close_qa_safely(reason="expired")
    print(report.report_digest(path.read_text(encoding="utf-8")))
    print("\n" + report.handoff_digest(handoff))
    print(f"\nREPORT: {path}")
    warm = "the browser stays warm for the next page or run (qa-mem session-close closes it)"
    print(f"pruned {pruned} snapshot and temp files; " + (f"the explorer's browser: {closed}" if closed else warm))
    if repeat_line := _repeat_blocked_summary(run, slug):
        print(repeat_line)
    print("next-action: " + json.dumps(nxt))
    return 0


def _repeat_blocked_summary(run: Path, slug: str) -> str:
    """When any case on `slug` ended BLOCKED on 2+ attempts, summarize it with recent run denial/tool_fail counts so
    the coordinator diagnoses qa-sdet vs app cause before asking the user for anything."""
    from . import plugin_log

    doc = run_folder.load(run, slug)
    repeated = [
        c
        for c in plan_file.entries(doc or {}, "cases")
        if core.case_status(c.get("status")) == "BLOCKED"
        and isinstance(c.get("blocked_attempts"), int)
        and not isinstance(c.get("blocked_attempts"), bool)
        and c["blocked_attempts"] >= 2
    ]
    if not repeated:
        return ""
    events = [e for _, e in plugin_log.read_events(core.qa_out_of(run))[0] if e.get("run") == run.name]
    denials = sum(1 for e in events if e.get("type") == "denial")
    tool_fails = sum(1 for e in events if e.get("type") == "tool_fail")
    hook_errors = sum(1 for e in events if e.get("type") == "hook_error")
    items = "; ".join(
        f"{_flat(c.get('id'))} ({c['blocked_attempts']}x, blocked_by={core.block_reason(c.get('blocked_by'))}"
        + (
            f": {core.short(_flat(c.get('notes') or c.get('actual')), 80)}"
            if (c.get("notes") or c.get("actual"))
            else ""
        )
        + ")"
        for c in repeated
    )
    counts = f"{denials} denial(s), {tool_fails} tool_fail(s)" + (
        f", {hook_errors} hook_error(s)" if hook_errors else ""
    )
    return (
        f"REPEAT BLOCKED: {items} — plugin-log for {run.name}: {counts}. "
        f"Diagnose qa-sdet (guard/brief/window math) vs the case (run-setup.md, Repairing a case) vs app cause first "
        f"(`qa-mem plugin-log show --run '{run.name}'`); "
        "if qa-sdet caused it, say so and log with `qa-mem plugin-log note --kind bug --severity high '<cause>'`; "
        "never ask for another window or a user workaround for a tool gap."
    )


def _teardown_precheck(proj: Path, run: Path, slug: str) -> int:
    """Lightweight teardown for a `--mode precheck` explorer: stops marker, prunes temp files, prints precheck
    summary + next-action, keeps browser warm unless session/browser blocked, and never writes REPORT.md, ingests
    page visits, or resets approvals."""
    from . import precheck

    doc = precheck.attempt_doc(run, slug)  # an earlier attempt's block is not this one's (#250)
    marker_stop(proj)
    pruned = prune(proj, run=run)
    closed = ""
    if doc.status == "blocked" and doc.block_scope == "session":
        nxt = {"action": "recover_sso", "block_scope": "session", "reason": doc.summary or "session expired"}
        closed = session.close_qa_safely(reason="expired")
    elif doc.status == "blocked" and doc.block_scope == "browser":
        nxt = {"action": "abort", "block_scope": "browser", "reason": doc.summary or "browser failed"}
        closed = session.close_qa_safely(reason="crashed")
    else:
        nxt = {
            "action": "continue",
            "block_scope": doc.block_scope if doc.status == "blocked" else "",
            "reason": doc.summary if doc.status == "blocked" else "",
        }
    print(f"PRECHECK ({run.name}, {slug}): {len(doc.checks)} check(s) recorded")
    for r in doc.checks:
        print(f"- {r.case_id}#{r.index} {r.status.upper()}: {r.observed}")
    if doc.status == "blocked":
        print(f"PRECHECK BLOCKED ({doc.block_scope or 'page'}): {doc.summary}")
    warm = "the browser stays warm for the next precheck or run (qa-mem session-close closes it)"
    print(f"pruned {pruned} snapshot and temp files; " + (f"the explorer's browser: {closed}" if closed else warm))
    print("next-action: " + json.dumps(nxt))
    return 0
