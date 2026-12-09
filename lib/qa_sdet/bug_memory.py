"""The bugs memory keeps, and their sightings: every write to them and every move of a bug's status (a run's sighting,
a FIXED bug seen again: REGRESSED, and back when that sighting goes; a one-run OPEN bug dropped; bug-status and
bug-sync), and the reads more than one module makes. Analysis with one reader (a card's bug blocks, gaps' scores)
stays with it."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time

from . import core

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from pathlib import Path

    from .ingest import Stamp

BUG_COLS = "hash,page,severity,status,title,symptom,seen_count,jira_key,draft_path"
LISTING = 30  # the newest bugs of a status `qa-mem bugs` and prep list


# In store's upsert: this sighting makes a FIXED bug REGRESSED. ? is 1 for a run that hadn't listed the bug yet; a
# run older than the last sighting or than the fix (ingested late) predates them: no regression.
REGRESSES = (
    "status='FIXED' AND ? AND excluded.last_seen >= coalesce(last_seen, '') "
    "AND excluded.last_seen >= coalesce(fixed_ts, '')"
)


def _newest(col):
    """In store's upsert: the newer sighting's `col` when it names one; a late one (an older run) fills a gap only."""
    return (
        f"{col}=CASE WHEN excluded.last_seen >= coalesce(last_seen, '') THEN coalesce(excluded.{col}, {col}) "
        f"ELSE coalesce({col}, excluded.{col}) END"
    )


def new_hash(con: sqlite3.Connection, route: str, symptom: str) -> str:
    """The hash memory keeps a bug on `route` under (store's; `qa-mem hash` and bug-match hand it to the explorer):
    core.bug_hash, unless a bug on another page (core.same_page) holds it already. Then this bug is another one, and
    core.page_bug_hash also covers its route. `route` as core.norm_route gives it, `symptom` scrubbed and capped."""
    h = core.bug_hash(route, symptom)
    held = con.execute("SELECT page FROM bugs WHERE hash=?", (h,)).fetchone()
    return h if held is None or core.same_page(held[0], route) else core.page_bug_hash(route, symptom)


def _on_its_page(con, h, route):
    """Whether a sighting on `route` is on bug `h`'s own page (a new bug's is): only that one makes it REGRESSED."""
    held = con.execute("SELECT page FROM bugs WHERE hash=?", (h,)).fetchone()
    return held is None or core.same_page(held[0], route)


def store(con, bugs, stamp: Stamp):
    """The run file's bugs: each is upserted and sighted; one that an earlier version of the file listed and this one
    doesn't is un-sighted, and dropped when only this file ever saw it. `bugs`: ingest's rows (bug_row), each with the
    hash the run file gave (`given`, a prefix is fine) and every column already in the form it is stored in. Returns
    [(hash, page)] of the bugs dropped."""
    # sightings = which bugs this run file reported. A rewritten run.json (or a sibling's hook ingesting it
    # mid-run) replaces its earlier version: a bug it no longer lists is un-sighted (dropped when only it ever
    # saw it), and seen_count counts distinct run ids even when runs are re-ingested interleaved.
    src = str(stamp.src or "")
    before = {r[0] for r in con.execute("SELECT hash FROM sightings WHERE run_id=? AND src=?", (stamp.rid, src))}
    ran_as = lambda rid, h: con.execute("SELECT 1 FROM sightings WHERE run_id=? AND hash=?", (rid, h)).fetchone()
    ran = lambda h: ran_as(stamp.rid, h)
    now_seen, dropped = set(), []
    for b in bugs:
        given, h = b["given"], None
        if given:  # re-sighting of a known bug (prefix ok if unique)
            hits = con.execute(
                "SELECT hash FROM bugs WHERE hash >= ? AND hash < ?", core.prefix_bounds(given)
            ).fetchall()
            h = hits[0][0] if len(hits) == 1 else None
        if not h or h == core.bug_hash(b["route"], b["symptom"]):  # its own hash, not a bug it names: new_hash's
            h = new_hash(con, b["route"], b["symptom"])
        on_page = _on_its_page(con, h, b["route"])
        own = b["run_id"]  # results.carry_prior put back a bug an earlier attempt saw
        if own and own != stamp.rid and ran_as(own, h):
            continue  # that attempt's sighting counts it: nothing saw it again
        # a new sighting counts once; a bug from before sightings existed counts this run via last_run
        fresh = int(
            not ran(h) and not con.execute("SELECT 1 FROM bugs WHERE hash=? AND last_run=?", (h, stamp.rid)).fetchone()
        )
        regress = int(fresh and on_page)  # REGRESSES' `?`: seen again on another page, a FIXED bug stays FIXED
        now_seen.add(h)
        con.execute(
            "INSERT OR IGNORE INTO sightings(run_id,src,hash,page,build) VALUES(?,?,?,?,?)",
            (stamp.rid, src, h, b["route"], stamp.build),
        )  # where it showed: a shared-endpoint bug on another page too
        # a FIXED bug seen again by another run becomes REGRESSED.
        con.execute(
            "INSERT INTO bugs(hash,page,title,severity,classification,draft_path,first_seen,"
            "last_seen,last_run,symptom,heuristic,endpoint,pattern,ticket,first_build,last_build) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(hash) DO UPDATE SET "
            "first_build=coalesce(first_build, excluded.first_build), "
            "last_build=CASE WHEN excluded.last_build IS NOT NULL AND excluded.last_seen >= coalesce(last_seen, '') "
            "THEN excluded.last_build ELSE last_build END, "
            f"regressed_count=coalesce(regressed_count, 0) + CASE WHEN {REGRESSES} THEN 1 ELSE 0 END, "
            f"{_newest('heuristic')}, {_newest('endpoint')}, {_newest('pattern')}, {_newest('ticket')}, "
            "seen_count=seen_count + ?, "
            f"status=CASE WHEN {REGRESSES} THEN 'REGRESSED' ELSE status END, "
            f"regressed_by=CASE WHEN {REGRESSES} THEN excluded.last_run ELSE regressed_by END, "
            "last_run=CASE WHEN excluded.last_seen >= coalesce(last_seen, '') THEN excluded.last_run ELSE last_run END, "
            "last_seen=max(coalesce(last_seen, ''), excluded.last_seen), "
            "first_seen=min(coalesce(first_seen, excluded.first_seen), excluded.first_seen), "
            f"{_newest('severity')}, {_newest('classification')}, "
            f"{_newest('draft_path')}, "
            "symptom=coalesce(symptom, excluded.symptom)",
            (
                h,
                b["route"],
                b["title"],
                b["severity"],
                b["classification"],
                b["draft_path"],
                stamp.ts,
                stamp.ts,
                stamp.rid,
                b["symptom"],
                b["heuristic"],
                b["endpoint"],
                b["pattern"],
                b["ticket"],
                stamp.build if stamp.known else None,
                stamp.build if stamp.known else None,
                regress,
                fresh,
                regress,
                regress,
            ),
        )
    for h in before - now_seen:  # listed by an earlier version of this run.json only
        con.execute("DELETE FROM sightings WHERE run_id=? AND src=? AND hash=?", (stamp.rid, src, h))
        if ran(h):
            continue  # another file of the same run id still lists it
        con.execute(
            "UPDATE bugs SET seen_count=max(seen_count - 1, 0), "
            "last_run=CASE WHEN last_run=? THEN NULL ELSE last_run END WHERE hash=?",
            (stamp.rid, h),
        )
        _unregress(con, h, stamp.rid)
        # only this run ever saw it and the user hasn't triaged it: it was never a bug
        page = con.execute("SELECT page FROM bugs WHERE hash=?", (h,)).fetchone()
        gone = con.execute(
            "DELETE FROM bugs WHERE hash=? AND seen_count=0 AND status='OPEN' AND NOT EXISTS "
            "(SELECT 1 FROM sightings WHERE hash=?)",
            (h, h),
        ).rowcount
        if gone:
            dropped.append((h, page[0] if page else None))
    return dropped


def _unregress(con, h, rid):
    """The sighting by run `rid` that made a FIXED bug REGRESSED is gone (a checkpoint listed it, the final file didn't):
    another run that saw it on its own page since the fix keeps it REGRESSED, else it is FIXED again."""
    fixed = con.execute(
        "SELECT fixed_ts, page FROM bugs WHERE hash=? AND status='REGRESSED' AND regressed_by=?", (h, rid)
    ).fetchone()
    if not fixed:
        return
    since = next(
        (
            run_id
            for run_id, page in con.execute(
                "SELECT s.run_id, s.page FROM sightings s JOIN runs r ON r.id=s.run_id WHERE s.hash=? AND r.ts >= ? "
                "ORDER BY r.ts",
                (h, fixed[0]),
            )
            if core.same_page(page, fixed[1])
        ),
        None,
    )
    if since:
        con.execute("UPDATE bugs SET regressed_by=? WHERE hash=?", (since, h))
    else:
        con.execute(
            "UPDATE bugs SET status='FIXED', regressed_count=max(coalesce(regressed_count, 0) - 1, 0), "
            "regressed_by=NULL WHERE hash=?",
            (h,),
        )


def _stamp_fixed(con, h, only_filed):
    """The bug was fixed now, on the build memory last saw: a run that finished before it, ingested later, is no
    regression. `only_filed`: only while the bug is still FILED."""
    con.execute(
        "UPDATE bugs SET status='FIXED', fixed_ts=?, fixed_build=? WHERE hash=? AND (? OR status='FILED')",
        (core.now(), core.meta(con, "build"), h, int(not only_filed)),
    )


def mark_fixed(con, h):
    """bug-sync: a FILED bug whose Jira item was closed as fixed is FIXED."""
    _stamp_fixed(con, h, only_filed=True)


# what bug-sync reads, and the same bugs' Jira keys
SYNCED_STATUSES = ("FILED", "FIXED", "REGRESSED")
SYNCED = "FROM bugs WHERE status IN ('FILED', 'FIXED', 'REGRESSED') AND jira_key IS NOT NULL AND jira_key!=''"
SYNCED_ROWS = "SELECT hash, page, title, jira_key, status " + SYNCED
SYNCED_KEYS = "SELECT DISTINCT jira_key " + SYNCED + " ORDER BY jira_key"


def synced(con):
    """The bugs bug-sync reads Jira for (FILED, and FIXED or REGRESSED ones whose ticket may be reopened), as rows of
    hash, page, title, jira_key, status."""
    return con.execute(SYNCED_ROWS).fetchall()


def refile(con, h):
    """bug-sync: a FIXED or REGRESSED bug whose Jira item is open again is FILED: Jira tracks it until it closes."""
    con.execute("UPDATE bugs SET status='FILED' WHERE hash=? AND status IN ('FIXED', 'REGRESSED')", (h,))


@core.record
class BugState:
    """A bug as memory keeps it, as states reads it: what bug_standing decides a Bug's Jira standing from."""

    status: str  # its Bug status: OPEN, FILED, FIXED, INVALID or REGRESSED
    jira_key: str  # the Jira key memory links it to, as stored ('' for none): bug_standing counts a Jira key only
    seen: frozenset[str]  # the run ids that sighted it
    filed_runs: frozenset[str] | None  # the run ids that had when its Jira key was stored; None when memory stored none
    draft_path: str  # its draft's path, as bug_draft.resolve stored it ('' for none)


def states(con: sqlite3.Connection) -> dict[str, BugState]:
    """{hash: BugState} of every bug memory keeps."""
    seen: dict[str, set[str]] = {}
    for h, rid in con.execute("SELECT hash, run_id FROM sightings"):
        seen.setdefault(h, set()).add(rid)
    # a DB no qa-mem of this version has opened lacks the column: no filing is known
    q = "SELECT hash, status, jira_key, filed_runs, draft_path FROM bugs"
    if "filed_runs" not in {r[1] for r in con.execute("PRAGMA table_info(bugs)")}:
        q = "SELECT hash, status, jira_key, NULL, draft_path FROM bugs"
    return {
        r[0]: BugState(
            status=str(r[1] or ""),
            jira_key=str(r[2] or ""),
            seen=frozenset(seen.get(r[0], ())),
            filed_runs=_filed_runs(r[3]),
            draft_path=str(r[4] or ""),
        )
        for r in con.execute(q)
    }


def _filed_runs(text):
    """The run ids memory stored with a bug's Jira key (set_status), or None when it stored none."""
    try:
        runs = json.loads(text) if text else None
    except ValueError:
        return None
    return frozenset(map(str, runs)) if isinstance(runs, list) else None


def prune_sightings(con):
    """The sightings of runs memory no longer keeps go."""
    con.execute("DELETE FROM sightings WHERE run_id NOT IN (SELECT id FROM runs)")


def set_status(con: sqlite3.Connection, prefix: str, status: str, jira_key: str | None = None) -> tuple[bool, str]:
    """(done, message): the one bug whose hash starts with `prefix` gets `status` (and `jira_key`). FIXED stamps the fix
    time and build, so a run that finished before it, ingested later, is no regression (mark_fixed stamps the same)."""
    hits = [r[0] for r in con.execute("SELECT hash FROM bugs WHERE hash >= ? AND hash < ?", core.prefix_bounds(prefix))]
    if len(hits) != 1:  # an ambiguous prefix must not change several bugs at once
        return False, f"{len(hits)} bugs match '{prefix}'" + (
            ": " + ", ".join(hits[:10]) if hits else ""
        ) + "; give one hash"
    h = hits[0]
    with con:
        if jira_key is not None:  # who had seen it when it was filed: a run after that saw it again (bug_standing)
            seen = json.dumps(sorted({r[0] for r in con.execute("SELECT run_id FROM sightings WHERE hash=?", (h,))}))
            con.execute(
                "UPDATE bugs SET status=?, filed_runs=CASE WHEN jira_key IS ? AND filed_runs IS NOT NULL "
                "THEN filed_runs ELSE ? END, jira_key=? WHERE hash=?",
                (status, jira_key, seen, jira_key, h),
            )
        else:
            con.execute("UPDATE bugs SET status=? WHERE hash=?", (status, h))
        if status == "FIXED":
            _stamp_fixed(con, h, only_filed=False)
        # reopened, but its run files no longer list it (they were rewritten without it): it is no bug to track
        gone = con.execute(
            "DELETE FROM bugs WHERE hash=? AND status='OPEN' AND seen_count=0 AND NOT EXISTS "
            "(SELECT 1 FROM sightings WHERE hash=?)",
            (h, h),
        ).rowcount
    if gone:
        return True, f"removed {h}: no run lists this bug any more"
    return True, f"updated {h} -> {status}" + (f" ({jira_key})" if jira_key else "")


def listing(con, status="OPEN"):
    """`qa-mem bugs`: the newest LISTING bugs of `status` (or every status when `status == 'ALL'`), one line each,
    and how many older ones are not shown."""
    if status == "ALL":
        total = con.execute("SELECT count(*) FROM bugs").fetchone()[0]
        rows = con.execute("SELECT * FROM bugs ORDER BY last_seen DESC LIMIT ?", (LISTING,)).fetchall()
    else:
        total = con.execute("SELECT count(*) FROM bugs WHERE status=?", (status,)).fetchone()[0]
        rows = con.execute(
            "SELECT * FROM bugs WHERE status=? ORDER BY last_seen DESC LIMIT ?", (status, LISTING)
        ).fetchall()
    lines = [
        f"{x['hash']} {x['status']}"
        + (f" {x['jira_key']}" if x["jira_key"] else "")
        + f" [{x['severity'] or '?'}] {x['classification'] or '?'} {x['page']} {core.short(x['title'], 100)} "
        f"(seen {x['seen_count']}) {x['draft_path'] or ''}"
        for x in rows
    ]
    label = "bugs" if status == "ALL" else f"{status} bugs"
    if total > len(rows):
        lines.append(f"... {total - len(rows)} older {label} not shown (search facts or ask for a page's card)")
    return "\n".join(lines) or f"no {label}"


def sync_keys(con):
    """The Jira keys of every bug bug-sync reads (SYNCED), sorted."""
    return [r[0] for r in con.execute(SYNCED_KEYS)]


def sync_jql(con):
    """Read-only JQL covering every bug bug-sync reads (SYNCED) by its linked Jira key, or '' when none exist."""
    keys = sync_keys(con)
    return f"key in ({', '.join(keys)})" if keys else ""


MOVE_TRIES = 3  # a memory DB still locked after its busy timeout is tried again this often


def move_paths(old: Path, new: Path, con: sqlite3.Connection | None = None) -> bool:
    """The memory DB's paths under the moved folder (bug drafts, the run files that sighted a bug) moved with it. When
    `con` is None, opens the DB only if it already exists; a locked DB is tried again (MOVE_TRIES), and one still busy
    or unreadable is said, not fatal: the folder has moved already. Whether the paths are the new ones."""
    if con is None and not core.db_path().is_file():
        return True
    why: Exception | None = None
    for n in range(MOVE_TRIES):
        try:
            _move_paths(old, new, con)
            return True
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or n == MOVE_TRIES - 1:
                why = e
                break
            time.sleep(0.2 * (n + 1))
        except (sqlite3.Error, core.BadInput) as e:
            why = e
            break
    print(f"qa-mem: {old.name} -> {new.name}: the memory DB's paths were not updated ({why})", file=sys.stderr)
    return False


def _move_paths(old: Path, new: Path, con: sqlite3.Connection | None) -> None:
    was = str(old) + os.sep
    lo, hi = core.prefix_bounds(was)  # never LIKE: a _ or % in a path is no wildcard
    moved = (str(new) + os.sep, len(was) + 1, lo, hi)
    own = con is None
    db = core.connect() if con is None else con
    try:
        with db:
            db.execute(
                "UPDATE bugs SET draft_path = ? || substr(draft_path, ?) WHERE draft_path >= ? AND draft_path < ?",
                moved,
            )
            db.execute("UPDATE OR IGNORE sightings SET src = ? || substr(src, ?) WHERE src >= ? AND src < ?", moved)
            db.execute("DELETE FROM sightings WHERE src >= ? AND src < ?", (lo, hi))  # the new path had it already
    finally:
        if own:
            db.close()
