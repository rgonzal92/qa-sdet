"""Writes into the memory DB: `ingest` of a run JSON (checked by run_folder.check_run), a plan's questions, and
`ingest` on a folder, which the hooks run over every changed run file and code map."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import (
    bug_draft,
    bug_memory,
    cards,
    codemap,
    core,
    locators,
    memory,
    plan_file,
    run_folder,
    saved_walk,
    scrub,
    trace_memory,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping
    from typing import Any

    from .contracts import JsonObj, Known


@core.record
class Stamp:
    """What the rows stored from one run file go by: the run's id and build, when it finished, and the file."""

    rid: str  # the run's id
    build: str  # the build it ran on
    known: bool  # that build is known: only such a run verifies what it saw
    ts: str  # when the run finished
    run_dir: Path | None  # the folder of the run file: a bug's relative draft path starts there
    src: str | Path  # the run file itself: a rewrite of it replaces its bugs
    tenant: str | None = None  # the tenant it ran on (env.tenant): a fact marked "scope": "tenant" holds for it alone


def ingest(
    con: sqlite3.Connection, run: JsonObj, ts: str | None = None, run_dir: Path | None = None, src: str | Path = ""
) -> None:
    """Upsert one run.json dict. ts = when the run finished (file mtime); run_dir = folder of the run.json;
    src = the file it came from (a rewrite of that file replaces its bugs).
    Raises ValueError on bad shape."""
    run = locators.with_auto_locators(con, run, src)
    rid, build, known, pages, bug_list = run_folder.check_run(run)
    ts = ts or core.now()
    tenant = core.tenant(con, (run.get("env") or {}).get("tenant"))
    marked = sum(f.get("scope") == run_folder.TENANT_SCOPE for pg in pages for f in core.dicts(pg, "facts"))
    if marked and not tenant:
        print(
            f'qa-mem: run {rid}: {marked} fact{"s" if marked > 1 else ""} marked "scope": "tenant" but the run '
            "recorded no env.tenant: kept for every tenant",
            file=sys.stderr,
        )
    stamp = Stamp(rid=rid, build=build, known=known, ts=ts, run_dir=run_dir, src=src, tenant=tenant)
    _store(con, run, pages, bug_list, stamp)


def _store_page(con, pg, explored, stamp: Stamp, tested=True, spot=False):
    """One page of a run: the page row, its facts, locators, states and coverage. A run older than what memory holds
    (ingested late) adds what is new and never rolls the page back. A run that tested nothing (`tested` False: a crawl,
    or an older version's locators run: mode map) takes the page's build but is no visit: last_verified, what CHANGED SINCE LAST VISIT
    and gaps' 'source changed' count from, stays the last test run's. A spot-check (`spot`, ADR 0021) checked one
    component: what it found is kept, but the page row (its build, last_verified, explored) stays as it was."""
    route = pg["route"]
    old = con.execute("SELECT build, last_verified FROM pages WHERE route=?", (route,)).fetchone()
    # A run older than what we already know (ingested late) must not roll the page back.
    late = bool(old and old["last_verified"] and stamp.ts < old["last_verified"])
    # A late file of the page's current build still saw the current page: its new facts and locators count.
    same_build = bool(stamp.known and old and old["build"] == stamp.build)
    current = stamp.known and (not late or same_build)
    if (
        stamp.known and not late and old and old["build"] not in (stamp.build, core.UNKNOWN, None)
    ):  # new build: re-verify what was not seen on it (found by the code audit: a spot-check leaves the page row on
        # its old build, ADR 0021, so the next run of the same build staled what the spot-check had confirmed on it)
        con.execute(
            "UPDATE facts SET stale=1 WHERE page=? AND pinned=0 AND build IS NOT ?", (route, stamp.build)
        )  # the user's own stay
        locators.mark_stale(con, route, stamp.build)
    if spot:
        con.execute("INSERT OR IGNORE INTO pages(route, name, build) VALUES(?,?,?)", (route, None, None))
    elif late:
        con.execute("INSERT OR IGNORE INTO pages(route, name, build) VALUES(?,?,?)", (route, None, stamp.build))
    elif stamp.known:
        con.execute(
            "INSERT INTO pages(route, name, build, last_verified) VALUES(?,?,?,?) ON CONFLICT(route) DO UPDATE SET "
            "name=coalesce(excluded.name, name), build=excluded.build, "
            "last_verified=coalesce(excluded.last_verified, last_verified)",
            (route, core.cap(pg.get("name")) or None, stamp.build, stamp.ts if tested else None),
        )
    else:  # e.g. a plan from a ticket: knows the page, verified nothing
        con.execute(
            "INSERT INTO pages(route, name, build) VALUES(?,?,?) ON CONFLICT(route) DO UPDATE "
            "SET name=coalesce(name, excluded.name), build=coalesce(build, excluded.build)",
            (route, core.cap(pg.get("name")) or None, core.UNKNOWN),
        )
    if explored and not spot:
        con.execute("UPDATE pages SET explored=max(coalesce(explored, ''), ?) WHERE route=?", (stamp.ts, route))
    for f in pg.get("facts") or []:
        text = core.cap(f.get("text"))
        if text:
            # Only a verifying run (known build, not late) refreshes an existing fact.
            con.execute(
                "INSERT INTO facts(page,kind,text,source,build,ts,stale,scope) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(page, kind, text, coalesce(scope, '')) DO UPDATE SET "
                "source=CASE WHEN ? AND lower(coalesce(excluded.source, '')) = 'observed' "
                "THEN 'observed' ELSE source END, "  # a ticket rule the explorer has now seen
                "stale=CASE WHEN ? THEN 0 ELSE stale END, "
                "build=CASE WHEN ? THEN excluded.build ELSE build END, "
                "ts=CASE WHEN ? THEN excluded.ts ELSE ts END",
                (
                    route,
                    core.cap(f.get("kind"))[:30] or "note",
                    text,
                    core.cap(f.get("source")),
                    stamp.build,
                    stamp.ts,
                    int(late and not same_build),
                    stamp.tenant if f.get("scope") == run_folder.TENANT_SCOPE else None,  # unmarked: every tenant's
                    int(current),
                    int(current),
                    *(int(stamp.known and not late),) * 2,
                ),
            )
    if not late or same_build:
        # late + same build, or unknown-build plan on a verified page: add, never overwrite/un-stale verified
        keep_old = late or (not stamp.known and bool(old and old["build"] not in (core.UNKNOWN, None)))
        locators.save(con, route, pg.get("locators"), stamp.build, stamp.ts, keep_old)
    _store_states(con, route, pg, stamp)
    if not spot:
        _store_coverage(con, route, pg, stamp)


def _store_way_in(con, pages, target, stamp: Stamp):
    """A run that started on a page with no record id (`target`: its entry_route, else its target) and saw something on
    a detail page found a way in: kept as a transition when memory has none to that page, so `gaps` can send the next
    run there (found live: a detail page with 48 verified locators stayed under needs_id)."""
    if not target or "/:id" in target:
        return
    added = 0
    for pg in pages:
        to = pg["route"]
        if (
            "/:id" in to
            and any(pg.get(k) for k in ("locators", "facts", "coverage", "states"))
            and not con.execute("SELECT 1 FROM transitions WHERE to_route=? LIMIT 1", (to,)).fetchone()
        ):
            added += con.execute(
                "INSERT OR IGNORE INTO transitions VALUES(?,?,?,?,?,?,?)",
                (target, to, "", None, "detail-row", stamp.build, stamp.ts),
            ).rowcount
    if added:  # found by audit: these went past the cap _store_states keeps
        _cap_transitions(con, target)


def _store_coverage(con, route, pg, stamp: Stamp):
    """A page's coverage as the run reports it: one row per target, heuristic and build."""
    for c in pg.get("coverage") or []:
        if core.norm(c.get("heuristic")):
            # the newest run's result stands: a run.json ingested late must not put its older one back
            con.execute(
                "INSERT INTO coverage VALUES(?,?,?,?,?,?,?) ON CONFLICT(page,target,heuristic,build) "
                "DO UPDATE SET result=excluded.result, run_id=excluded.run_id, ts=excluded.ts "
                "WHERE excluded.ts >= coalesce(coverage.ts, '')",
                (
                    route,
                    core.cap(c.get("target")) or "*",
                    core.heuristic_id(c["heuristic"]),
                    core.coverage_result(c.get("result")),
                    stamp.build,
                    stamp.rid,
                    stamp.ts,
                ),
            )


def _over(con, sql, args):
    """Whether a cap has rows to drop: `sql` ends in LIMIT 1 OFFSET ? (the cap). A cap's delete sorts every row of the
    page; this reads cap + 1 of them."""
    return con.execute(sql, args).fetchone() is not None


def _cap_pages(con, pages):
    """Size caps: each page keeps its freshest facts (a pinned one always: memory.remember) per scope, so one tenant's
    never push out another's or those for every tenant (ADR 0016), and its freshest coverage and locators."""
    for pg in pages:  # size caps: keep the freshest knowledge per page
        r = pg["route"]
        if _over(con, "SELECT 1 FROM facts WHERE page=? LIMIT 1 OFFSET ?", (r, core.MAX_FACTS)):
            for (scope,) in con.execute("SELECT DISTINCT scope FROM facts WHERE page=?", (r,)).fetchall():
                con.execute(
                    "DELETE FROM facts WHERE page=? AND scope IS ? AND pinned=0 AND id NOT IN (SELECT id FROM facts "
                    "WHERE page=? AND scope IS ? ORDER BY pinned DESC, stale, ts DESC LIMIT ?)",
                    (r, scope, r, scope, core.MAX_FACTS),
                )
        if _over(con, "SELECT 1 FROM coverage WHERE page=? LIMIT 1 OFFSET ?", (r, core.MAX_COVERAGE)):
            con.execute(
                "DELETE FROM coverage WHERE page=? AND rowid NOT IN (SELECT rowid FROM coverage WHERE page=? "
                "ORDER BY ts DESC LIMIT ?)",
                (r, r, core.MAX_COVERAGE),
            )
        locators.cap_page(con, r)


def _store_bugs(con, bug_list, stamp: Stamp):
    """The run file's bugs to memory (bug_memory.store); a Jira key in place of a hash is a bug Jira tracks: none to
    store. A bug memory dropped on its own gets a notice."""
    rows = []
    for b in bug_list:
        ref = core.bug_ref(b.get("hash"))
        if ref.kind == "jira":
            continue  # a bug tracked in Jira, not a local one to create (BUG-n is a draft's id: created)
        rows.append(
            {
                "given": ref.value if ref.kind == "hash" else "",  # BUG-n, 'n/a', 'TBD', 'new': the bug is created
                "route": b["route"],
                "title": core.cap(b["title"]),
                "symptom": core.cap(b.get("symptom")) or core.cap(b["title"]),
                "run_id": str(b.get("run_id") or "").strip(),
                "severity": core.cap(b.get("severity"))[:20] or None,
                "classification": core.cap(b.get("classification"))[:20] or None,
                "draft_path": bug_draft.resolve(b.get("draft_path"), stamp.run_dir),
                "heuristic": core.heuristic_id(b["heuristic"]) if core.norm(b.get("heuristic")) else None,
                "endpoint": cards.endpoint(b.get("endpoint")),
                "pattern": memory.pattern_tag(b.get("pattern")),
                "ticket": core.cap(b.get("ticket"))[:30] or None,
            }
        )
    for h, page in bug_memory.store(con, rows, stamp):
        _bug_dropped(str(stamp.src or ""), h, page, stamp.rid)


def _store(con, run, pages, bug_list, stamp: Stamp):
    with con:
        statuses = [core.case_status(c.get("status")) for c in core.dicts(run, "cases")]
        con.execute(
            "INSERT OR REPLACE INTO runs(id,mode,target,build,status,summary,ts,cases_pass,cases_fail,cases_blocked,"
            "bugs_found) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                stamp.rid,
                core.cap(run.get("mode")) or None,
                core.cap(run.get("target")),
                stamp.build,
                core.cap(run.get("status")) or None,
                core.cap(run.get("summary")),
                stamp.ts,
                statuses.count("PASS"),
                statuses.count("FAIL"),
                statuses.count("BLOCKED"),
                len(bug_list),
            ),
        )
        # The deployed build only moves forward in time: an old run.json ingested late must not roll it back.
        if stamp.known and (core.meta(con, "build_ts") or "") <= stamp.ts:
            core.set_meta(con, "build", stamp.build)
            core.set_meta(con, "build_ts", stamp.ts)
            memory.stale_unverified(con, stamp.build)  # before this run's pages get their build
        # the last tenant, which cards filter by (ADR 0016): the newest run's that read one
        if stamp.tenant and (core.meta(con, "tenant_ts") or "") <= stamp.ts:
            core.set_meta(con, "tenant", stamp.tenant)
            core.set_meta(con, "tenant_ts", stamp.ts)
        # the read-only map (the crawl and the discover of older versions) and a blocked start test nothing
        from . import results  # the status by its first word, as every other reader: 'BLOCKED (sign-in expired)'

        tested = core.norm(run.get("mode")) != "map"
        explored = tested and results.first_word(run.get("status")) != "blocked"
        mode = run_folder.mode(core.as_text(run.get("mode")).strip())
        spot = bool(mode and not mode.visit)  # a spot-check checked one component, not the page (ADR 0021)
        for pg in locators.owned(con, pages, run.get("target")):
            _store_page(con, pg, explored, stamp, tested, spot)
        _cap_pages(con, pages)
        _store_bugs(con, bug_list, stamp)
        target = (
            core.norm_route(core.cap(run.get("target")))
            if str(run.get("target") or "").startswith(("/", "http", "#"))
            else ""
        )
        _store_questions(con, _unscoped(run.get("questions")), target or "*", stamp.ts, tenant=stamp.tenant)
        entry = str(run.get("entry_route") or "")
        _store_way_in(con, pages, core.norm_route(core.cap(entry)) if entry.startswith(("/", "#")) else target, stamp)
        if explored and target and not spot:
            _store_blind_spots(con, run, target, stamp)
        if (
            _over(con, "SELECT 1 FROM runs LIMIT 1 OFFSET ?", (core.MAX_RUNS,))
            and con.execute(
                "DELETE FROM runs WHERE id NOT IN (SELECT id FROM runs ORDER BY ts DESC LIMIT ?)", (core.MAX_RUNS,)
            ).rowcount
        ):
            bug_memory.prune_sightings(con)


def _bug_dropped(src, h, page, rid):
    """A `bug_dropped` notice in the plugin log of the project the run file sits in: memory deleted a bug on its own (a
    checkpoint of the run listed it, the final file didn't). Best effort; no run folder, no notice."""
    try:
        run_dir = next((p for p in Path(src).parents if core.is_run_dir(p)), None) if src else None
        if run_dir is not None:
            from . import plugin_log

            plugin_log.append_event(run_dir, "notice", {"kind": "bug_dropped", "hash": h, "route": page, "run": rid})
    except Exception:  # noqa: BLE001, S110 - a notice must never fail an ingest
        pass


BLIND_SPOTS_PER_PAGE = 50


def _store_blind_spots(con, run, page, stamp: Stamp):
    """The ledger of what runs leave untested, per page: each `not_tested` line of the run counts once per run. A line
    a later COMPLETED run no longer repeats is marked resolved (covered, or no longer deferred); repeating it again
    reopens it. An unfinished run says nothing about what a finished one left out."""
    from . import results

    for cat, text in results.not_tested(run):
        if cat == "heuristic":  # a heuristic left out by choice (outside the charter, a read-only page) blocks nothing
            continue
        con.execute(
            "INSERT INTO blind_spots(page,category,text,build,first_seen,last_seen,last_run) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(page,category,text) DO UPDATE SET seen_runs=seen_runs + (last_run IS NOT excluded.last_run), "
            "last_run=excluded.last_run, build=excluded.build, last_seen=excluded.last_seen, resolved=0 "
            "WHERE excluded.last_seen >= coalesce(blind_spots.last_seen, '')",
            (page, cat, core.cap(text), stamp.build, stamp.ts, stamp.ts, stamp.rid),
        )
    if results.first_word(run.get("status")) == "completed":  # 'COMPLETED (saturated)' too
        con.execute(
            "UPDATE blind_spots SET resolved=1 WHERE page=? AND last_run IS NOT ? AND last_seen <= ?",
            (page, stamp.rid, stamp.ts),
        )
    if _over(con, "SELECT 1 FROM blind_spots WHERE page=? LIMIT 1 OFFSET ?", (page, BLIND_SPOTS_PER_PAGE)):
        con.execute(
            "DELETE FROM blind_spots WHERE page=? AND rowid NOT IN (SELECT rowid FROM blind_spots WHERE page=? "
            "ORDER BY last_seen DESC, rowid DESC LIMIT ?)",
            (page, page, BLIND_SPOTS_PER_PAGE),
        )


STATES_PER_PAGE = 60
TRANSITIONS_PER_PAGE = 100  # the newest ways out of a page


_NEWER = "excluded.ts >= coalesce(ts, '')"  # in an upsert's SET: the run is not older than the stored row


def _store_states(con, route, pg, stamp: Stamp):
    """A page's in-page states (tab, dialog, drawer, wizard step, query view) and the pages it leads to, as reported. A
    state visited on a build stays visited for that build; a new build makes it due again."""
    for st in core.dicts(pg, "states"):
        key = core.cap(st.get("key"))[:120]
        if not key:
            continue
        said = core.norm(st.get("status"))
        status = (
            "visited"
            if said in ("visited", "done", "opened", "checked")
            else "blocked"
            if said == "blocked"
            else "unvisited"
        )
        con.execute(
            "INSERT INTO page_states VALUES(?,?,?,?,?,?,?) ON CONFLICT(page, state_key) DO UPDATE SET "
            # a run older than the stored one (ingested late) fills in a kind or trigger the stored one lacks and adds
            # a visit on the stored build, nothing else: no roll back
            f"kind=CASE WHEN {_NEWER} THEN coalesce(excluded.kind, kind) ELSE coalesce(kind, excluded.kind) END, "
            f"trigger=CASE WHEN {_NEWER} THEN coalesce(excluded.trigger, trigger) "
            "ELSE coalesce(trigger, excluded.trigger) END, "
            f"status=CASE WHEN NOT ({_NEWER} OR (excluded.status='visited' AND excluded.build IS build)) THEN status "
            "WHEN status='visited' AND build IS excluded.build AND excluded.status!='visited' THEN status "
            f"ELSE excluded.status END, build=CASE WHEN {_NEWER} THEN excluded.build ELSE build END, "
            "ts=max(coalesce(ts, ''), excluded.ts)",
            (
                route,
                key,
                core.cap(st.get("kind"))[:30] or None,
                core.cap(st.get("trigger"))[:200] or None,
                status,
                stamp.build,
                stamp.ts,
            ),
        )
    if _over(con, "SELECT 1 FROM page_states WHERE page=? LIMIT 1 OFFSET ?", (route, STATES_PER_PAGE)):
        con.execute(
            "DELETE FROM page_states WHERE page=? AND state_key NOT IN (SELECT state_key FROM page_states WHERE "
            "page=? ORDER BY ts DESC LIMIT ?)",
            (route, route, STATES_PER_PAGE),
        )
    for t in core.dicts(pg, "transitions"):
        to = core.norm_route(core.cap(t.get("to")))
        if not to or to == route:
            continue
        sample = core.cap(scrub.redact(core.as_text(t.get("sample_path"))))  # a number (check_run takes one) is no path
        try:  # its path, and its hash when that is a route (/#/zones/12): never a query string
            at = (
                urlsplit(sample if "://" in sample else "http://x" + sample)
                if sample.startswith(("/", "http"))
                else None
            )
            sample = at.path + core.route_hash(at.fragment) if at else ""
        except ValueError:
            sample = ""
        con.execute(
            "INSERT OR IGNORE INTO pages(route) VALUES(?)", (to,)
        )  # known from a link: its card can say how to reach it
        con.execute(
            "INSERT INTO transitions VALUES(?,?,?,?,?,?,?) ON CONFLICT(from_route, to_route, trigger) DO UPDATE SET "
            # late: it fills in a sample path or kind the stored one lacks, and rolls nothing back
            f"sample_path=CASE WHEN {_NEWER} THEN coalesce(excluded.sample_path, sample_path) "
            "ELSE coalesce(sample_path, excluded.sample_path) END, "
            f"kind=CASE WHEN {_NEWER} THEN coalesce(excluded.kind, kind) ELSE coalesce(kind, excluded.kind) END, "
            f"build=CASE WHEN {_NEWER} THEN excluded.build ELSE build END, ts=max(coalesce(ts, ''), excluded.ts)",
            (
                route,
                to,
                core.cap(t.get("trigger"))[:120],
                sample or None,
                core.cap(t.get("kind"))[:30] or None,
                stamp.build,
                stamp.ts,
            ),
        )
    _cap_transitions(con, route)


def _cap_transitions(con, route):
    """The newest TRANSITIONS_PER_PAGE transitions out of `route` stay."""
    if _over(con, "SELECT 1 FROM transitions WHERE from_route=? LIMIT 1 OFFSET ?", (route, TRANSITIONS_PER_PAGE)):
        con.execute(
            "DELETE FROM transitions WHERE from_route=? AND rowid NOT IN (SELECT rowid FROM transitions WHERE "
            "from_route=? ORDER BY ts DESC, rowid DESC LIMIT ?)",
            (route, route, TRANSITIONS_PER_PAGE),
        )


def _unscoped(items):
    """A run file's questions without a `scope`: only a plan or the tester's answer gives a decision a tenant."""
    items = items if isinstance(items, list) else []
    return [{k: v for k, v in x.items() if k != "scope"} if isinstance(x, dict) else x for x in items]


def _store_questions(con, items, page, ts, ticket=None, tenant=None):
    """Upsert questions (strings, or {text, status, answer, ticket, scope}) asked on `page` ('*': app-wide). A resolved
    one with its answer stays resolved when a later run asks it again: answered questions become DECISIONS on cards.
    A `scope` names the one tenant a question holds for (ADR 0016). An open one asked for every tenant is left out
    while its text is answered for `tenant` (the run's, or the last one), which it would show beside on that card."""
    for x in items if isinstance(items, list) else []:
        q = x if isinstance(x, dict) else {"text": x} if isinstance(x, str) else {}
        text = core.cap(q.get("text")) if q and isinstance(q.get("text"), str) else ""
        if not text:
            continue
        resolved = str(q.get("status") or "").strip().lower() == "resolved"
        answer = core.cap(q.get("answer")) if isinstance(q.get("answer"), str) else ""
        tk = t if isinstance(t := q.get("ticket"), str) and t.strip() else ticket
        scope = core.tenant(con, q.get("scope")) if isinstance(q.get("scope"), str) else None
        if (
            not resolved
            and not scope
            and tenant
            and con.execute(
                "SELECT 1 FROM questions WHERE page IN (?, '*') AND text=? AND scope=? AND status='resolved'",
                (page, text, tenant),
            ).fetchone()
        ):
            continue
        con.execute(
            "INSERT INTO questions(page,ticket,text,status,answer,first_seen,last_seen,scope) VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(page, text, coalesce(scope, '')) DO UPDATE SET "
            "last_seen=max(coalesce(last_seen,''), excluded.last_seen), "
            "ticket=coalesce(ticket, excluded.ticket), "
            "status=CASE WHEN excluded.status='resolved' THEN 'resolved' ELSE status END, "
            "answer=CASE WHEN excluded.status='resolved' AND excluded.answer!='' THEN excluded.answer ELSE answer END",
            (page, tk, text, "resolved" if resolved else "open", answer, ts, ts, scope),
        )


SIGNALS_PER_PAGE = 100


def _store_signals(con, run, f, ts, known: Known | None = None):
    """Upsert the unexplained app signals of run file f for its page. `known` (Known): a triage of it made already is
    taken for the same run, and this one is left there for the next reader (the stop hook's owed). Runs come in any
    order (a crashed attempt's file is saved late) and again (teardown writes the logs again): the last run, build,
    time and sample move only for a run no older than the last, the first ones back only for an older run than the
    first, and a run counts once in seen_runs while it is the first or the last one (a run between them ingested again
    counts again: no run list is kept)."""
    from . import signals

    found = run_folder.page_of(f)
    if found is None or not any(run_folder.browser_file(*found, k).is_file() for k in ("requests", "console")):
        return
    rdir, slug = found
    target = str(run.get("target") or "")
    page = core.norm_route(target) if target.startswith(("/", "http", "#")) else "*"
    rid, build = str(run.get("run_id")), core.norm_build(core.txt(run.get("build"), "build"))
    at, known = str(Path(f).resolve()), {} if known is None else known
    t = known[at][1] if at in known and known[at][0] == run else signals.triage_signals(rdir, slug, run)
    known[at] = (run, t)
    # the run is the newest, or the oldest, seen (every SET of the upsert reads the stored row as it was)
    last = "(last_seen IS NULL OR excluded.last_seen >= last_seen)"
    first = "(first_seen IS NULL OR excluded.first_seen < first_seen)"
    with con:
        for key, _, _ in t.app:
            ks = signals.signal_key(key)
            if ks:
                con.execute(
                    "INSERT INTO signals(page,kind,sig_key,sample,first_build,last_build,first_seen,last_seen,"
                    "first_run,last_run) VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(page,kind,sig_key) DO UPDATE SET "
                    "seen_runs=seen_runs + (excluded.last_run IS NOT last_run AND excluded.last_run IS NOT first_run), "
                    f"last_run=CASE WHEN {last} THEN excluded.last_run ELSE last_run END, "
                    f"last_build=CASE WHEN {last} THEN excluded.last_build ELSE last_build END, "
                    f"sample=CASE WHEN {last} THEN excluded.sample ELSE sample END, "
                    f"last_seen=CASE WHEN {last} THEN excluded.last_seen ELSE last_seen END, "
                    f"first_run=CASE WHEN {first} THEN excluded.first_run ELSE first_run END, "
                    f"first_build=CASE WHEN {first} THEN excluded.first_build ELSE first_build END, "
                    f"first_seen=CASE WHEN {first} THEN excluded.first_seen ELSE first_seen END",
                    (page, ks[0], ks[1], core.cap(key)[:300], build, build, ts, ts, rid, rid),
                )
        # the cap is on ACTIVE ones: IGNORED ones stay, and never push one out (found by audit)
        if _over(
            con, "SELECT 1 FROM signals WHERE page=? AND status='ACTIVE' LIMIT 1 OFFSET ?", (page, SIGNALS_PER_PAGE)
        ):
            con.execute(
                "DELETE FROM signals WHERE page=? AND status='ACTIVE' AND id NOT IN (SELECT id FROM signals WHERE "
                "page=? AND status='ACTIVE' ORDER BY last_seen DESC LIMIT ?)",
                (page, page, SIGNALS_PER_PAGE),
            )


OBSERVED_PER_PAGE = 100  # freshest shapes kept per page


def _store_observed(con, run, f, ts, known: Known | None = None):
    """The calls the run's browser made (its request log), kept per page and build as (method, path shape, status
    class): never a query string, a body or a host outside allowedHosts. A GraphQL or RPC call whose operation
    `qa-mem body-check` read (its bodies file) is kept as `/graphql#savenote` too, so a code map that names
    its operations sees which ones ran. The read-only crawl is skipped (one log for many pages). `known`:
    _store_signals', whose triage holds them (signals.Triage.observed): the files are read once."""
    from . import signals

    found = run_folder.page_of(f)
    if found is None:  # not a page's run file: no browser logs beside it
        return
    rdir, slug = found
    log = run_folder.browser_file(rdir, slug, "requests")
    target = str(run.get("target") or "")
    if not log.is_file() or core.norm(run.get("mode")) == "map" or not target.startswith(("/", "http", "#")):
        return
    page, build = core.norm_route(target), core.norm_build(core.txt(run.get("build"), "build"))
    at, known = str(Path(f).resolve()), {} if known is None else known
    t = known[at][1] if at in known and known[at][0] == run else signals.triage_signals(rdir, slug, run)
    known[at] = (run, t)
    rows = t.observed
    with con:
        for method, shape, klass in rows:
            con.execute(
                "INSERT INTO observed_endpoints(method,path,status_class,route,build,ts) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(route,method,path,status_class,build) DO UPDATE SET ts=max(ts, excluded.ts)",
                (method, shape, klass, page, build, ts),
            )
        if _over(con, "SELECT 1 FROM observed_endpoints WHERE route=? LIMIT 1 OFFSET ?", (page, OBSERVED_PER_PAGE)):
            con.execute(
                "DELETE FROM observed_endpoints WHERE route=? AND rowid NOT IN (SELECT rowid FROM observed_endpoints "
                "WHERE route=? ORDER BY ts DESC, rowid DESC LIMIT ?)",
                (page, page, OBSERVED_PER_PAGE),
            )


def _apply_corrections(con, plan, applied: set[str] | None = None):
    """A plan's structured memory_corrections (ADR 0018): `fact_id` marks that fact stale when the user didn't pin it
    (never deleted: a run that sees it again makes it current), `trace_id` with `location` or `route` drops that one
    confirmed location from the trace. A plain line, or an id memory doesn't have, changes nothing. The caller holds
    the transaction. Read through plan_file.corrections: one written alone is a list of one. Each is applied once:
    `applied` holds the digests of the plan's corrections applied before (its sentinel's), and gets this pass's (a
    later edit of the plan must not stale a fact a run saw again since: found by audit). {facts, consumers}: how many
    changed."""
    done = {"facts": 0, "consumers": 0}
    applied = set() if applied is None else applied
    for c in plan_file.corrections(plan):
        if not isinstance(c, dict):
            continue
        digest = hashlib.sha1(json.dumps(c, sort_keys=True).encode(), usedforsecurity=False).hexdigest()[:12]
        if digest in applied:
            continue
        applied.add(digest)
        fact, tid = c.get("fact_id"), c.get("trace_id")
        if isinstance(fact, int) and not isinstance(fact, bool):
            done["facts"] += con.execute("UPDATE facts SET stale=1 WHERE id=? AND pinned=0", (fact,)).rowcount
        if isinstance(tid, int) and not isinstance(tid, bool):
            done["consumers"] += trace_memory.invalidate_consumer(
                con, tid, location=core.as_text(c.get("location")), route=core.as_text(c.get("route"))
            )
    return done


INGESTED = ".ingested"  # a sentinel's file name is its file's with this added
TRACE_PENDING = "trace-pending: "  # a plan's held trace: it waits for a clean repo (retried, trace only)
DROPPED_ROWS = "dropped rows: "  # the rows a code map lost
LOGS = "logs: "  # a run file's logs' stats (_logs_stamp)
STAT = "stat: "  # the file's own stat once it had settled
APPLIED = "corrections applied: "  # a plan's memory corrections applied, by digest (_apply_corrections)
HEADS = "trace heads: "  # a held trace's repos' HEADs as the plan read them (JSON): moved, the trace is dropped
TRACE_STATUS = "trace: "  # a plan's trace-ingest outcome (`stored #N (...)` or `skipped (<reason>)`)
HELD_CHECKED = "trace checked: "  # a held trace's last retry epoch and repo state stamp (cooldown)


@core.record
class Sentinel:
    """`<file>.ingested`, beside each file ingest read: what it read of it. Its lines, in the order every qa-mem
    version wrote them: the sha1, the time, then each optional line that has a value (TRACE_PENDING or DROPPED_ROWS,
    LOGS, STAT, APPLIED, HEADS, TRACE_STATUS and HELD_CHECKED). Its sha1 holds the content, so clock skew or copied
    mtimes can't cause loops."""

    sha1: str  # the content's sha1 when it was ingested: the file is unchanged while it matches
    time: str  # when it was ingested
    held: str | None = None  # a plan whose trace a dirty repo held back: why (None: not held)
    dropped: str = ""  # a code map's dropped rows, as apply_codemap counted them ('' for none)
    logs: str = ""  # a run file's logs' stats, as _logs_stamp gives them ('' for none)
    stat: str = ""  # '<mtime_ns> <ctime_ns> <size>' once the file had settled, so it is not read again ('' not yet)
    applied: str = ""  # a plan's memory corrections applied, their digests space-separated ('' for none)
    heads: str = ""  # a held trace's {repo: HEAD} as the plan read them, JSON ('' for none)
    trace: str = ""  # a plan's trace-ingest outcome (`stored #N (...)` or `skipped (<reason>)`, '' for none)
    checked: str = ""  # '<epoch> <repo stamp>' of the last held-trace retry (cooldown; '' before first retry)


def _sentinel_path(f):
    return f.with_name(f.name + INGESTED)


def read_sentinel(f) -> Sentinel | None:
    """The sentinel of file f, None when there is none: line 1 its sha1, line 2 its time, each optional line read by
    its prefix (the first of each)."""
    try:
        lines = _sentinel_path(Path(f)).read_text().rstrip("\n").split("\n")
    except OSError:
        return None
    rest = lines[2:]
    line = lambda prefix: next((x[len(prefix) :] for x in rest if x.startswith(prefix)), None)
    return Sentinel(
        sha1=lines[0],
        time=lines[1] if len(lines) > 1 else "",
        held=line(TRACE_PENDING),
        dropped=line(DROPPED_ROWS) or "",
        logs=line(LOGS) or "",
        stat=line(STAT) or "",
        applied=line(APPLIED) or "",
        heads=line(HEADS) or "",
        trace=line(TRACE_STATUS) or "",
        checked=line(HELD_CHECKED) or "",
    )


def write_sentinel(f, s: Sentinel) -> None:
    """Write file f's sentinel: its lines in their order, an optional one only when it has a value."""
    optional = ((TRACE_PENDING, s.held), (DROPPED_ROWS, s.dropped or None), (LOGS, s.logs or None),
                (STAT, s.stat or None), (APPLIED, s.applied or None), (HEADS, s.heads or None),
                (TRACE_STATUS, s.trace or None), (HELD_CHECKED, s.checked or None))  # fmt: skip
    core.write(
        _sentinel_path(Path(f)), f"{s.sha1}\n{s.time}\n" + "".join(f"{k}{v}\n" for k, v in optional if v is not None)
    )


def held_trace(plan) -> str:
    """Why a dirty repo held back the trace of this plan.json (its sentinel says), '' when none did."""
    s = read_sentinel(plan)
    return (s.held or "") if s else ""


def skipped_trace(plan) -> str:
    """Why trace ingest skipped a plan.json whose `source_analysis` listed files (non-dirty reason), else ''."""
    s = read_sentinel(plan)
    if not s or s.held or not s.trace.startswith("skipped ("):
        return ""
    reason = s.trace[len("skipped (") :].rstrip(")")
    if reason in ("no source_analysis summary", "no source files in source_analysis"):
        return ""
    return reason


def plan_trace_status(plan_path: str | Path) -> dict[str, str]:
    """Read-only trace-ingest status of `plan_path` from its `.ingested` sentinel (never opens the DB)."""
    p = Path(plan_path)
    try:
        digest = hashlib.sha1(p.read_bytes(), usedforsecurity=False).hexdigest()
    except OSError:
        return {"state": "missing", "detail": "plan.json unreadable"}
    s = read_sentinel(p)
    if s is None or s.sha1 != digest:
        qa_out = core.qa_out_of(p.parent.parent)
        return {
            "state": "pending",
            "detail": f"not ingested since last edit (run `qa-mem ingest '{qa_out}'` or edit with Write/Edit)",
        }
    if s.held:
        return {"state": "held", "detail": f"held ({s.held}); retried automatically once clean", "ingested_at": s.time}
    if s.trace:
        state = "stored" if s.trace.startswith("stored ") else "skipped"
        detail = f"{s.trace} at {s.time}" if state == "stored" and s.time else s.trace
        return {"state": state, "detail": detail, "ingested_at": s.time}
    return {"state": "ingested", "detail": f"ingested at {s.time}", "ingested_at": s.time}


@core.record
class PlanOpts:
    """Optional context for `ingest_plan`: project folder, notice file, held-trace retry flag, applied corrections,
    and a per-batch cache of `backend_trace.discover_repos` results."""

    project: Path | None = None  # the project folder holding qa-out (fallback repo)
    notice_at: Path | None = None  # plan.json path for partial-ingest notices
    trace_only: bool = False  # True when retrying a trace a dirty repo held back
    applied: set[str] | None = None  # correction digests already applied (mutated with new ones)
    root_cache: dict[tuple[str, ...], list[str]] | None = None  # per-batch cache of discover_repos(roots)


def _lacks_repo(item: object) -> bool:
    if isinstance(item, dict):
        src = item.get("src") if item.get("src") is not None else item.get("file")
        return bool(core.as_text(src).strip()) and not core.as_text(item.get("repo")).strip()
    return isinstance(item, str) and bool(item.strip())


def _needs_root_repos(plan: Mapping[str, Any]) -> bool:
    """Whether any tracked source file in `plan` lacks an explicit `repo` path and needs `sourceRoots` fallback."""
    sa = plan.get("source_analysis")
    if not isinstance(sa, dict):
        return False
    if isinstance(sa.get("files"), list) and any(_lacks_repo(x) for x in sa["files"]):
        return True
    if isinstance(sa.get("components"), list):
        for comp in sa["components"]:
            if not isinstance(comp, dict):
                continue
            if isinstance(comp.get("location"), str) and comp["location"].strip():
                return True
            if isinstance(comp.get("files"), list) and any(_lacks_repo(x) for x in comp["files"]):
                return True
    if isinstance(plan.get("impact_map"), list):
        for entry in plan["impact_map"]:
            if (
                isinstance(entry, dict)
                and isinstance(entry.get("files"), list)
                and any(_lacks_repo(x) for x in entry["files"])
            ):
                return True
    return False


def ingest_plan(con, plan, ts, opts: PlanOpts | None = None):
    """A plan.json's questions (app-wide '*', tagged with their ticket), its structured memory corrections, and any
    reusable source-trace knowledge from clean repos (`source_analysis` + verified `impact_map`). Trace extraction is
    best effort so missing or partial optional fields never fail question ingestion or park `plan.json`. Returns
    {corrected: {facts, consumers}, trace: save_trace's result or None}."""
    o = opts or PlanOpts()
    out = {"corrected": {"facts": 0, "consumers": 0}, "trace": None}
    if not isinstance(plan, dict):
        return out
    keys = [t["key"] for t in plan_file.tickets(plan)]
    sa = plan.get("source_analysis")
    if not o.trace_only:
        with con:
            _store_questions(
                con, plan.get("questions"), "*", ts, keys[0] if len(keys) == 1 else None, tenant=core.last_tenant(con)
            )
            out["corrected"] = _apply_corrections(con, plan, o.applied)
    if not isinstance(sa, dict):
        return out
    cfg = core.config()
    roots = core.strs(cfg, "sourceRoots")
    root_repos: list[str] = []
    if roots and _needs_root_repos(plan):
        key = tuple(roots)
        if o.root_cache is not None and key in o.root_cache:
            root_repos = o.root_cache[key]
        else:
            from . import backend_trace

            root_repos = backend_trace.discover_repos(roots)
            if o.root_cache is not None:
                o.root_cache[key] = root_repos
    fallbacks = [
        *core.strs(cfg, "sourcePaths"),
        *(r for r, _, _ in codemap.codemap_repos(con)),
        *([str(o.project)] if o.project else []),
        *root_repos,
    ]
    try:
        out["trace"] = trace_memory.ingest_plan_trace(con, plan, ts, fallback_repos=fallbacks)
    except sqlite3.OperationalError:
        raise
    except (OSError, ValueError, TypeError, sqlite3.DatabaseError) as e:
        print(f"qa-mem: trace of plan.json not kept: {e}", file=sys.stderr)
        if o.notice_at is not None:
            _notice(
                o.notice_at,
                "ingest_partial",
                {"part": "trace", "file": "plan.json", "error_type": type(e).__name__, "detail": str(e)},
            )
    return out


def _tree(root):
    """The tree `ingest` reads for a path: its project's qa-out (a run folder, qa-out or the project given)."""
    return core.qa_out_of(root)


HELD_RETRY_SECONDS = 60  # cooldown between retries of a held plan.json trace while its dirty repo looks unchanged


def _held_repos(held: str, heads: str) -> list[str]:
    repos: list[str] = []
    if held.startswith("dirty repo:"):
        r = held[len("dirty repo:") :].strip()
        if r:
            repos.append(r)
    try:
        was = json.loads(heads) if heads else {}
    except ValueError:
        was = {}
    if isinstance(was, dict):
        for r in was:
            if isinstance(r, str) and r and r not in repos:
                repos.append(r)
    return sorted(repos)


def _held_repo_stamp(held: str, heads: str) -> str:
    """Fast, subprocess-free fingerprint of a held trace's repos' HEADs and git index stats."""
    repos = _held_repos(held, heads)
    if not repos:
        return ""
    meta = trace_memory.live_repo_meta(repos)
    parts = []
    for r in repos:
        head = str((meta.get(r) or {}).get("head") or "")
        idx = "-"
        if gd := trace_memory._git_dirs(r):
            try:
                st = os.stat(os.path.join(gd[0], "index"))
                idx = f"{st.st_ino}:{st.st_mtime_ns}:{st.st_size}"
            except OSError:
                pass
        parts.append(f"{r}\0{head}\0{idx}")
    return hashlib.sha1("\n".join(parts).encode(), usedforsecurity=False).hexdigest()[:16]


def _held_cooling(was: Sentinel, now: float, cooldown: float) -> bool:
    """Whether a held plan.json trace was retried within `cooldown` seconds and its dirty repo's git state is unchanged."""
    if cooldown <= 0 or not was.checked:
        return False
    ts_s, _, stamp = was.checked.partition(" ")
    try:
        checked_at = float(ts_s)
    except ValueError:
        return False
    if now - checked_at >= cooldown or now < checked_at - 5:
        return False
    return bool(stamp) and _held_repo_stamp(was.held or "", was.heads) == stamp


def ingest_pending(
    root,
    only=None,
    known: Known | None = None,
    include_codemaps: bool = True,
    held_cooldown: float = HELD_RETRY_SECONDS,
):
    """Scrub the project's qa-out (its stamp: qa-out/.scrubbed), then ingest every run file and (when
    `include_codemaps` is True: qa-mapper stop or manual CLI ingest) code map that changed since its last ingest;
    `only`: that one file of the tree (a plan.json as it is written), scrubbed and ingested alone. `known` (Known): the
    triages of run files made already, taken for the same run; each made here is added to it. Never raises. Touches
    nothing when root doesn't exist, and no DB when there is nothing new (the hook runs everywhere)."""
    root = _tree(root)
    if not root.is_dir() or root.is_symlink():
        return 0
    if only is None:  # the files it leaves clean are read below as they are, never redacted twice (#206)
        clean = scrub.scrub_tree(root, held=run_folder.write_lock)
    else:
        clean = {scrub.scrub_file(Path(only), run_folder.write_lock)} - {""}
    if not (
        todo := pending(root, only, include_codemaps=include_codemaps, held_cooldown=held_cooldown)
    ):  # the common case on every stop: nothing new, so no DB, no lock
        return 0
    if not os.environ.get("QA_MEM_DB"):  # the config's app names the DB: unreadable, the runs would be stamped into
        try:  # default.db and never reach the app's once it is fixed; they wait for the next hook run instead
            core.config(strict=True)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            print(f"qa-mem: run files not saved to memory until {core.CONFIG} is readable: {e}", file=sys.stderr)
            _notice(root, "config_unreadable", {"detail": str(e)})
            LAST_SUMMARY["retry"] = LAST_SUMMARY.get("retry", 0) + len(todo)
            return 0
    db = core.db_path()
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(db.with_suffix(".lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # Stop and SubagentStop may fire together
        todo = pending(
            root, only, include_codemaps=include_codemaps, held_cooldown=held_cooldown
        )  # re-read under the lock: another hook may have ingested or the agent rewritten
        if not todo:
            return 0
        con = core.connect()
        try:
            return _ingest_files(con, todo, known, clean)
        finally:
            con.close()


def _first_line(p):
    try:
        return p.read_text().split("\n", 1)[0]
    except OSError:
        return None


def _run_dirs(root):
    """qa-out's run folders: in tickets/ and at its top (workspace.ticket_and_plan_dirs), and in runs/; never through a
    link, a folder's or its data folder's (a planted one must not pull another project's runs into this memory)."""
    runs = Path(root) / "runs"
    try:
        explore = [] if runs.is_symlink() else [d for d in runs.iterdir() if d.is_dir() and not d.is_symlink()]
    except OSError:
        explore = []
    return [d for d in (*workspace.ticket_and_plan_dirs(root), *explore) if not run_folder.data(d).is_symlink()]


@core.record
class Pending:
    """A file ingest reads next, and what its sentinel will say once it is read."""

    file: Path  # the run file, plan.json or code map
    data: bytes  # its content as read
    mtime: float  # its mtime: when its run finished (finished), and the order files are read in
    sha1: str  # the content's sha1
    stat: str  # its stat once it had settled, else '' (Sentinel.stat)
    logs: str  # its logs' stats (Sentinel.logs)
    trace_only: bool  # the same plan, its trace a dirty repo held back: retry the trace alone


def pending(
    root,
    only=None,
    include_codemaps: bool = True,
    held_cooldown: float = HELD_RETRY_SECONDS,
) -> list[Pending]:
    """The run files, plan.json and (when `include_codemaps`) code-map-*.json whose content changed since their last
    ingest, or a run file whose logs did (_logs_stamp), or a plan whose trace a dirty repo held back (trace only:
    Sentinel.held, throttled by `held_cooldown` while its dirty repo's git state is unchanged), oldest first. A file
    whose sentinel has its stat, unchanged since, is not read again; a settled one whose sentinel lacks it gets it now."""
    out, now = [], time.time()
    settled_by = time.time_ns() - SETTLE_NS
    cooldown = 0.0 if only is not None else held_cooldown
    for f in (
        [Path(only)]
        if only is not None
        else [
            *(f for d in _run_dirs(root) for f in (*run_folder.run_files(d), run_folder.plan(d)) if f.exists()),
            *((root / "init").glob("code-map-*.json") if include_codemaps else ()),
        ]
    ):  # run folders: tickets in qa-out/tickets (older ones and plans in qa-out), every other run in qa-out/runs;
        # code maps in qa-out/init (ingested only for qa-mapper stop or manual CLI ingest)
        try:
            st = f.stat()  # before the read: a write after it changes the stat the next pass sees
            stamp = f"{st.st_mtime_ns} {st.st_ctime_ns} {st.st_size}"
            was = read_sentinel(f) or Sentinel("", "")
            logs = _logs_stamp(f)
            same_logs = was.logs == logs
            held = was.held is not None  # a plan's trace a dirty repo held back
            if was.stat == stamp and same_logs and (not held or _held_cooling(was, now, cooldown)):
                continue
            data = f.read_bytes()
        except OSError:
            continue
        digest = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        # racy-git: a write within SETTLE_NS of the last one may leave the same stat behind (a coarse clock)
        settled = max(st.st_mtime_ns, st.st_ctime_ns) <= settled_by
        if was.sha1 == digest and same_logs and held:  # the same plan: retry its trace alone
            if _held_cooling(was, now, cooldown):
                if settled and was.stat != stamp:
                    try:
                        write_sentinel(f, core.replace(was, stat=stamp))
                    except OSError:
                        pass
                continue
            out.append(Pending(f, data, st.st_mtime, digest, stamp if settled else "", logs, True))
            continue
        if was.sha1 == digest and same_logs:
            if settled:  # ingested before it settled (or by an older qa-mem): its stat is safe to keep now
                try:
                    write_sentinel(f, core.replace(was, stat=stamp))
                except OSError:
                    pass  # a read-only folder: it is read and hashed each time, as before
            continue
        if _first_line(f.with_name(f.name + ".error")) != digest:
            out.append(Pending(f, data, st.st_mtime, digest, stamp if settled else "", logs, False))
    return sorted(out, key=lambda x: x.mtime)


def _logs_stamp(f):
    """'<stat of the request log> <stat of the console log> <stat of the auto-locators>' ('-' for one that is
    missing) of run file f (its sentinel's logs line), '' for another file or a run with none: teardown, or a run that
    never called finish, writes them after the run file was ingested (found by audit), and its signals, calls and
    locators are read from them."""
    page = run_folder.page_of(f)
    if page is None:
        return ""
    parts = []
    for kind in ("requests", "console", "auto-locators"):
        try:
            st = run_folder.browser_file(*page, kind).stat()
            parts.append(f"{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_size}")
        except OSError:
            parts.append("-")
    if parts[2] == "-":  # no sidecar: the stamp an older version wrote, so its runs aren't ingested again
        parts.pop()
    return "" if set(parts) == {"-"} else " ".join(parts)


SETTLE_NS = 2_000_000_000  # a file this long untouched keeps a stat no later write can repeat


PARKED = []  # run.json / code-map files this process could not ingest (shown to the agent by the hook)
LAST_SUMMARY: dict[str, int] = {}  # counts for manual `qa-mem ingest <dir>` stdout summary (cleared per at_stop)


def parked(f):
    """The error ingest parked run file or code map `f` with, while the file is unchanged since; else None."""
    f = Path(f)
    try:
        digest = hashlib.sha1(f.read_bytes(), usedforsecurity=False).hexdigest()
        lines = f.with_name(f.name + ".error").read_text().split("\n")
    except OSError:
        return None
    return lines[1].split(" ", 1)[-1] if lines[0] == digest and len(lines) > 1 else None


def init_status(init_dir):
    """{total, ingested, dropped_rows: {out: note}, retry: [{area, scan, out, reason}], remap: [{repo, why,
    scan_again}]} for the newest codemap-scan in init_dir: a mapper chunk (a scan file with files to read) is settled
    when its code map, written for that scan, is ingested. Maps written but not read yet are ingested first. `remap`:
    the repos whose routes moved once their map landed (codemap.check_routes); `scan_again`: the same codemap-scan
    lists the files to map again."""
    d = Path(init_dir)
    if d.is_dir():
        ingest_pending(d)
    scans = []
    for f in sorted(d.glob("scan-*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            sid = str(data.get("scan_id") or "")
            repos = [r for r in data.get("repos") or [] if isinstance(r, dict)]
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        m = re.search(r"(\d{8}-\d{6})$", sid)
        if m and any(r.get("files") for r in repos):  # nothing to read: settled, no mapper
            scans.append((m.group(1), f, data))
    newest = max((x[0] for x in scans), default="")
    out: dict[str, Any] = {"total": 0, "ingested": 0, "dropped_rows": {}, "retry": []}
    for stamp, f, data in scans:
        if stamp != newest:
            continue  # a scan file left from an earlier scan
        cm = f.with_name("code-map-" + f.name[len("scan-") :])
        out["total"] += 1
        retry = lambda why: out["retry"].append(
            {"area": data.get("area"), "scan": str(f), "out": str(cm), "reason": why}  # noqa: B023 - called in this loop pass
        )
        try:
            body = cm.read_bytes()
        except OSError:
            retry("no code map written")
            continue
        try:
            written_for = json.loads(body).get("scan_id")
        except (ValueError, AttributeError):
            written_for = data.get("scan_id")  # unreadable: its .error says why
        if written_for != data.get("scan_id"):
            retry(f"the code map was written for an older scan ({written_for})")
        elif err := parked(cm):
            retry(err)
        elif (s := read_sentinel(cm)) and s.sha1 == hashlib.sha1(body, usedforsecurity=False).hexdigest():
            out["ingested"] += 1
            if s.dropped:
                out["dropped_rows"][str(cm)] = s.dropped
        else:
            retry("not ingested (the memory DB was busy): run init-status again")
    out["remap"] = []
    out["route_warnings"] = []
    known_routes: set[str] = set()
    routes_candidates: list[Path] = []
    for stamp, _f, data in scans:
        if stamp == newest and isinstance(data.get("routes_file"), str) and data["routes_file"]:
            rp = Path(data["routes_file"])
            if rp not in routes_candidates:
                routes_candidates.append(rp)
    for name in ("scan-routes.json", "routes.json"):
        rp = d / name
        if rp not in routes_candidates:
            routes_candidates.append(rp)
    for routes_doc in routes_candidates:
        if not routes_doc.is_file():
            continue
        try:
            rdata = json.loads(routes_doc.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(rdata, dict) or not any(
            isinstance(rdata.get(k), list) for k in ("router_routes", "shell_routes")
        ):
            continue
        for r in rdata.get("router_routes") or ():
            if isinstance(r, dict) and r.get("route"):
                known_routes.add(core.norm_route(r["route"]))
        no_router = not known_routes
        for r in rdata.get("shell_routes") or ():
            if isinstance(r, dict) and r.get("route") and (r.get("router_match") or no_router):
                known_routes.add(core.norm_route(r["route"]))
        break
    if core.db_path().exists():
        con = core.connect()
        try:
            out["remap"] = codemap.remap_notes(con)
            router_pages = {
                core.norm_route(row["page"])
                for row in con.execute(
                    "SELECT page, value FROM codemap WHERE kind='route' AND area='frontend' AND page!='*'"
                )
                if not codemap.MODULE_RE.fullmatch(str(row["value"] or ""))
            }
            if not known_routes:
                known_routes |= router_pages
                if known_routes:
                    for shell_route, (_, mod_route) in codemap.module_bindings(con).items():
                        if mod_route in known_routes:
                            known_routes.add(shell_route)
            if router_pages:
                for shell_route, (_, mod_route) in sorted(codemap.module_bindings(con).items()):
                    if mod_route not in router_pages:
                        out["route_warnings"].append(f"shell route '{shell_route}' -> '{mod_route}' (no router entry)")
        finally:
            con.close()
    if known_routes:
        for stamp, f, data in scans:
            if stamp != newest or data.get("area") != "frontend":
                continue
            cm = f.with_name("code-map-" + f.name[len("scan-") :])
            try:
                rows = json.loads(cm.read_text(encoding="utf-8")).get("rows") or []
            except (OSError, ValueError, AttributeError, TypeError):
                continue
            unknown: dict[str, int] = {}
            for r in rows:
                if not isinstance(r, dict) or r.get("kind") == "route":
                    continue
                pg = core.norm_route(str(r.get("page") or ""))
                if not pg or pg == "*" or pg in known_routes:
                    continue
                unknown[pg] = unknown.get(pg, 0) + 1
            for pg, cnt in sorted(unknown.items()):
                out["route_warnings"].append(f"{cm.name}: {cnt} row{'s' * (cnt != 1)} on '{pg}' (not in router routes)")
    return out


def parked_codemaps(root):
    """["<file>: <error>"] for the code maps in qa-out/init parked and unchanged since."""
    root = _tree(root)
    return [f"{f}: {e}" for f in sorted((root / "init").glob("code-map-*.json")) if (e := parked(f))]


FEEDBACK_LINES = 3  # an explorer's lines about the plugin itself, per run


def _log_feedback(run, f):
    """The run file's `plugin_feedback` (what its explorer says of the plugin itself: a tips recipe that failed, a card
    line that was false) as `agent_note` events of the project's plugin log: FEEDBACK_LINES a run at most, each once
    however often the file is rewritten. The guard keeps `qa-mem plugin-log` for the user, so this is the explorer's
    one way to say it. The words are an agent's, and a page may have steered them: the log and the digest set them
    apart from the user's own notes."""
    said = run.get("plugin_feedback")
    lines = [x for x in said if isinstance(x, str) and x.strip()] if isinstance(said, list) else []
    if not lines:
        return
    from . import plugin_log

    qa_out, rid = core.qa_out_of(f), str(run.get("run_id"))  # the log is its qa-out's
    known = [e.get("text") for _, e in plugin_log.read_events(qa_out)[0] if e.get("type") == "agent_note"
             and e.get("run_id") == rid]  # fmt: skip
    for text in (plugin_log.scrub_text(core.cap(x), 300) for x in lines):
        if text not in known and len(known) < FEEDBACK_LINES:
            known.append(text)
            plugin_log.append_event(
                qa_out,
                "agent_note",
                {
                    "agent": "qa-explorer",
                    "run": (page[0] if (page := run_folder.page_of(f)) else f.parent).name,  # a legacy one: its folder
                    "slug": run_folder.slug_of(f),
                    "run_id": rid,
                    "text": text,
                },
            )


def finished(mtime):
    """When the run of a run file with this mtime finished; never in the future (a skewed mtime would freeze the current
    build). The hook and `qa-mem ingest` both date a run by it, so an old file loaded by hand is a late run too."""
    return datetime.fromtimestamp(min(mtime, time.time()), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _notice(where, kind, fields):
    from . import plugin_log  # the hook's path: imported only when there is something to say

    plugin_log.notice(where, kind, fields)


def _log_codemap(f, cm, dropped):
    """A code map's 1-line run_summary in the plugin log (one in qa-out/init): its rows and the rows dropped."""
    from . import plugin_log

    rows_n = len(cm.get("rows")) if isinstance(cm.get("rows"), list) else 0
    lost = sum(n for n in dropped.values() if isinstance(n, int))
    fields = {"run": "init", "slug": f.stem, "mode": "map", "status": "COMPLETED", "bugs_found": 0, "rows": rows_n}
    plugin_log.append_event(
        f.parent.parent,
        "run_summary",
        {**fields, "dropped_rows": lost, "audit_issues": lost, "missing_run_file": False},
    )


def _store_extras(con, doc, f, ts, known: Known | None = None):
    """What else a run file gives memory, each part best effort (it never parks the run; what it loses is logged):
    the browser signals no bug explains (a baseline across runs), the calls its browser made as shapes (what the card's
    UNEXERCISED ENDPOINTS reads). A locked DB is raised: the whole file is retried on the next hook run. `known`:
    _store_signals'; one is made here when none is given, so both parts read the browser's files once."""
    known = {} if known is None else known
    stores = (
        ("signals", lambda: _store_signals(con, doc, f, ts, known)),
        ("requests", lambda: _store_observed(con, doc, f, ts, known)),
    )
    for part, store in stores:
        try:
            store()
        except sqlite3.OperationalError:
            raise
        except (OSError, ValueError, sqlite3.DatabaseError) as e:
            print(f"qa-mem: {part} of {f.name} not kept: {e}", file=sys.stderr)
            what = {"part": part, "file": f.name, "error_type": type(e).__name__, "detail": str(e)}
            _notice(f, "ingest_partial", what)


def _heads(run_dir, repos) -> str:
    """A held trace's {repo: HEAD} as JSON: the saved walk's (plan time) for a repo it read, else as the repo is now
    (the plan was just written); '' when no repo has a HEAD."""
    walk = saved_walk.read(run_dir).repo_heads
    now = trace_memory.live_repo_meta([r for r in repos or () if isinstance(r, str)])
    heads = {r: walk.get(r) or m.get("head") for r, m in now.items() if walk.get(r) or m.get("head")}
    return json.dumps(heads, sort_keys=True) if heads else ""


def _moved(heads: str) -> str:
    """The first repo of a held trace's heads (its sentinel's) whose HEAD is not the one the plan read; ''."""
    try:
        was = json.loads(heads) if heads else {}
    except ValueError:
        return ""
    now = trace_memory.live_repo_meta(list(was)) if isinstance(was, dict) else {}
    return next((r for r, h in was.items() if now.get(r, {}).get("head") != h), "")


_SURROGATE_ESCAPE_RE = re.compile(rb"\\u[dD][89abcdefABCDEF]")  # a lone surrogate's JSON escape: redact_json drops it


def _read_json(data: bytes, clean: set[str], digest: str):
    """A run file or code map as ingest stores it: redact_json's, unless the scrub left these very bytes clean
    (scrub_tree's sha1s) and no surrogate escape is in them, which redact_json makes SQLite-safe (#206: a new run file
    was redacted twice in one Stop hook)."""
    doc = json.loads(data)
    return doc if digest in clean and not _SURROGATE_ESCAPE_RE.search(data) else scrub.redact_json(doc)


def _ingest_files(con, todo: list[Pending], known: Known | None = None, clean: set[str] | None = None):
    clean = clean or set()
    n = 0
    root_cache: dict[tuple[str, ...], list[str]] = {}
    for idx, p in enumerate(todo):
        f, data, digest = p.file, p.data, p.sha1
        err = f.with_name(f.name + ".error")
        ts = finished(p.mtime)
        try:
            held, dropped_note, trace_note, checked, was = None, "", "", "", read_sentinel(f) or Sentinel("", "")
            applied, heads = set(was.applied.split()), was.heads
            if f.name == "plan.json" and p.trace_only and (moved := _moved(heads)):
                print(f"qa-mem: trace of {f} not kept: {moved} moved since the plan read it", file=sys.stderr)
                heads = ""  # given up: the files it would anchor are not the ones the plan read
                trace_note = f"skipped ({moved} moved since the plan read it)"
                LAST_SUMMARY["plans"] = LAST_SUMMARY.get("plans", 0) + 1
                LAST_SUMMARY["skipped"] = LAST_SUMMARY.get("skipped", 0) + 1
            elif f.name == "plan.json":
                plan = plan_file.parse(data)
                project = core.project_of(f.parent.parent)
                res = ingest_plan(con, plan, ts, PlanOpts(project, f, p.trace_only, applied, root_cache))
                tr = res.get("trace") or {}
                reason = str(tr.get("reason") or "")
                held = reason if reason.startswith("dirty repo:") else None
                heads = (heads or _heads(f.parent.parent, tr.get("repos"))) if held else ""
                checked = f"{time.time():.3f} {_held_repo_stamp(held, heads)}" if held and p.trace_only else ""
                LAST_SUMMARY["plans"] = LAST_SUMMARY.get("plans", 0) + 1
                if tr.get("stored"):
                    ev = int(tr.get("evicted") or 0)
                    ev_part = f", evicted {ev} older hint{'s' if ev != 1 else ''}" if ev else ""
                    trace_note = f"stored #{tr['id']} ({tr.get('hints', 0)} hints, {tr.get('files', 0)} files{ev_part})"
                    LAST_SUMMARY["stored"] = LAST_SUMMARY.get("stored", 0) + 1
                    LAST_SUMMARY["hints"] = LAST_SUMMARY.get("hints", 0) + int(tr.get("hints") or 0)
                    LAST_SUMMARY["evicted"] = LAST_SUMMARY.get("evicted", 0) + ev
                elif held:
                    LAST_SUMMARY["held"] = LAST_SUMMARY.get("held", 0) + 1
                elif reason:
                    trace_note = f"skipped ({reason})"
                    LAST_SUMMARY["skipped"] = LAST_SUMMARY.get("skipped", 0) + 1
            elif f.name.startswith("code-map-"):
                cm = _read_json(data, clean, digest)
                dropped = codemap.apply_codemap(con, cm, codemap.load_scan(cm, f), ts)
                dropped_note = str(dropped) if dropped else ""
                if f.parent.name == "init":
                    _log_codemap(f, cm, dropped)
            else:
                doc = _read_json(data, clean, digest)
                ingest(con, doc, ts, f.parent, f.resolve())  # also files the mtime-based scrub skipped
                _log_feedback(doc, f)
                _store_extras(con, doc, f, ts, known)
            write_sentinel(
                f,
                Sentinel(
                    digest,
                    core.now(),
                    held,
                    dropped_note,
                    p.logs,
                    p.stat,
                    " ".join(sorted(applied)),
                    heads,
                    trace_note,
                    checked,
                ),
            )
            err.unlink(missing_ok=True)
            n += 1
            LAST_SUMMARY["files"] = LAST_SUMMARY.get("files", 0) + 1
        except sqlite3.OperationalError as e:  # transient (e.g. DB locked): retry on the next hook run
            print(f"qa-mem: will retry {f}: {e}", file=sys.stderr)
            _notice(f, "ingest_retry", {"file": f.name, "error_type": type(e).__name__, "detail": str(e)})
            LAST_SUMMARY["retry"] = LAST_SUMMARY.get("retry", 0) + (len(todo) - idx)
            break  # the others would each wait out the same lock, past the hook's time: the next hook takes them
        except Exception as e:  # noqa: BLE001 - bad file: park it until it is rewritten
            if type(e) is sqlite3.DatabaseError:  # the DB itself (malformed, not a database), not the file: retry
                print(f"qa-mem: will retry {f}: the memory DB failed: {e}", file=sys.stderr)
                _notice(f, "ingest_retry", {"file": f.name, "error_type": type(e).__name__, "detail": str(e)})
                LAST_SUMMARY["retry"] = LAST_SUMMARY.get("retry", 0) + 1
                continue
            core.write(err, f"{digest}\n{core.now()} {type(e).__name__}: {e}\n")
            print(f"qa-mem: skipped {f}: {e}", file=sys.stderr)
            PARKED.append(f"{f}: {type(e).__name__}: {e}")
            LAST_SUMMARY["errors"] = LAST_SUMMARY.get("errors", 0) + 1
    return n
