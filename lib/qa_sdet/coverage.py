"""What memory says a page's checks covered, the queries the page card and `gaps`/`blindspots` share: each takes the
pages it reads (`routes`, None for every page), so one page and every page run the same SQL. Coverage on a build and
the checks carried over from earlier ones, FIXED bugs' re-checks and the settled ones, unvisited in-page states,
unexercised endpoints, untested code rules, and the source files git says changed since a page's last visit."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime

from . import codemap, core, run_folder

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Mapping, Sequence


@core.record
class Sources:
    """What one card or one `gaps` call asks git: one `git log` per repo answers every question of the call. Made
    fresh for each call, never kept on the connection: a commit between two calls shows on the second."""

    floor: str  # the oldest time a question of the call reaches back to ('' when unknown): each log starts there
    logs: dict  # {repo: (when its log starts, {file: newest commit time} or None when git failed)}
    since: str | None = None  # the card's carried_since: when its checks carried over from earlier builds start
    carried: dict[str, str] | None = None  # {route: since} across the page's group (card and gaps read alike)


# a run that visited its page: neither a crawl (an older version's mode map) nor a spot-check (ADR 0021: one component)
NO_VISIT = ("map", *(m.name for m in run_folder.MODES if not m.visit))
VISITED = f"lower(coalesce(mode, '')) NOT IN ({', '.join(repr(m) for m in NO_VISIT)})"
# heuristics that try to break a rule: only these clear a code-map rule from UNTESTED TARGETS (a happy-path save of a
# valid value proves nothing about the rule)
ADVERSARIAL = {
    "boundary",
    "empty-null",
    "invalid-format",
    "unicode-whitespace",
    "duplicate",
    "sequence-repeat",
    "error-handling",
    "permissions",
}
# coverage that counts on a build (params: build, a week ago): runs that couldn't read the build count for a week
ON_BUILD = "((build=? AND build!='unknown') OR (build='unknown' AND ts >= ?))"
CARRY_DAYS = 14  # a check carried over to a new build counts this long after it ran (P10): a full re-test, staggered
# a check carried over (params: the current build, since): one on another known build, not blocked, a heuristic of the
# card's (a fixed bug's re-check, other:regression, belongs to its build)
CARRIED = (
    "(build IS NOT NULL AND build NOT IN ('unknown', ?) AND ts >= ? AND result IS NOT 'blocked' "
    f"AND heuristic IN ({','.join('?' * len(core.HEURISTICS))}))"
)
ISO_RE = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")  # a time as source_changes reads it
GIT_WORKERS = 6


def _pick(routes: Sequence[str] | None, col: str = "page") -> str:
    """The SQL that keeps `routes` (none: every page), to follow a WHERE clause; its parameters are `routes`."""
    return f" AND {col} IN ({','.join('?' * len(routes))})" if routes is not None else ""


def carry_cutoff() -> str:
    return datetime.fromtimestamp(time.time() - CARRY_DAYS * 86400, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def on_build(build, ts, current, week):
    """ON_BUILD for a row already read: on `current` (a known build), or on an unknown build within the week."""
    return (current is not None and build == current and current != core.UNKNOWN) or (
        build == core.UNKNOWN and ts is not None and ts >= week
    )


# ---------- visits and source changes
def last_visits(con, pages) -> dict[str, str]:
    """{route: when it was last visited} of `pages` (rows with route and last_verified): its last verification, else
    (build never read) its last visiting run's time (a crawl, an older version's mode map, and a spot-check are none)."""
    verified = {pg["route"]: pg["last_verified"] for pg in pages if pg["last_verified"]}
    if all(pg["route"] in verified for pg in pages):
        return verified
    visits: dict[str, str] = {}  # a page no run verified (its build never read, or a crawl's): its last test run
    for target, ts in con.execute(f"SELECT target, ts FROM runs WHERE ts IS NOT NULL AND {VISITED}"):
        r = core.norm_route(target)
        visits[r] = max(visits.get(r, ""), ts)
    return verified | {
        pg["route"]: visits[pg["route"]] for pg in pages if not pg["last_verified"] and visits.get(pg["route"])
    }


def git_floor(con, visits: Mapping[str, str], build, routes: Sequence[str] | None = None) -> str:
    """The oldest time a card's or a `gaps` call's git questions (Sources) reach back to: the oldest of `visits`, the
    oldest check that may carry over (CARRY_DAYS), the oldest re-check of a FIXED bug of `routes` ('' when none)."""
    times = list(visits.values())
    if build and build != core.UNKNOWN:
        times.append(carry_cutoff())
    times.append(
        con.execute(
            "SELECT min(c.ts) FROM coverage c JOIN bugs b ON b.hash=lower(trim(c.target)) AND b.page=c.page "
            "WHERE c.heuristic='other:regression' AND b.status='FIXED'" + _pick(routes, "c.page"),
            tuple(routes or ()),
        ).fetchone()[0]
    )
    return min((t for t in times if t and ISO_RE.fullmatch(t)), default="")


def source_changes(con, verified, src: Sources | None = None):
    """({page: [src, ...]}, [repos git couldn't read]): the files of each visited page (its code-map rows and the
    backend rows of the endpoints it calls) that a commit touched after the page was last verified. Source HEAD may be
    ahead of the deployed build: a hint, not proof. A submodule's files are mapped under the parent repo, whose log
    names only the submodule folder when it moves: that counts as a change to every mapped file under it."""
    files, by_repo = {}, {}
    for page, ts in verified.items():
        try:
            when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        except ValueError:
            continue
        files[page] = (when, {(x["repo"], x["src"]) for x in codemap.codemap_rows(con, page) if x["src"]})
        for repo, _ in files[page][1]:
            by_repo.setdefault(repo, []).append(ts)
    repo_starts: dict[str, str] = {}
    uncached: list[tuple[str, str]] = []
    for repo, stamps in sorted(by_repo.items()):
        since = min(stamps)
        if src is not None and repo in src.logs and src.logs[repo][0] <= since:
            continue
        start = min(since, src.floor) if src is not None and src.floor else since
        repo_starts[repo] = start
        uncached.append((repo, start))
    fetched: dict[str, dict[str, int] | None] = {}
    if len(uncached) > 1 and not core.GIT_SLOW:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(GIT_WORKERS, len(uncached))) as pool:
            fetched = dict(
                zip(
                    (repo for repo, _ in uncached),
                    pool.map(lambda item: _file_times(item[0], item[1], None), uncached),
                    strict=True,
                )
            )
    newest, failed = {}, []
    for repo, stamps in sorted(by_repo.items()):
        if repo in fetched:
            times = fetched[repo]
            if src is not None:
                src.logs[repo] = (repo_starts[repo], times)
        else:
            times = _file_times(repo, min(stamps), src)
        if times is None:
            failed.append(repo)
            continue
        newest.update({(repo, f): t for f, t in times.items()})
    # the file itself, or a folder above it (only a submodule shows up in the log as a folder)
    stamp = lambda repo, src: max(
        newest.get((repo, src[:i]), 0) for i in [len(src)] + [m.start() for m in re.finditer("/", src)]
    )
    changed = {}
    for page, (when, fs) in files.items():
        hit = sorted(src for repo, src in fs if stamp(repo, src) > when)
        if hit:
            changed[page] = hit
    return changed, failed


def _file_times(repo, since, src: Sources | None):
    """{file: its newest commit time} of the commits since `since` in `repo`, or None when git can't say. With `src`,
    one log from src.floor answers every later question of the call that reaches back no further."""
    if src is not None and repo in src.logs and src.logs[repo][0] <= since:
        return src.logs[repo][1]
    start = min(since, src.floor) if src is not None and src.floor else since
    # --first-parent -m: a merged branch counts when it landed; --no-renames: a renamed file's old path is listed
    log = (
        None
        if core.GIT_SLOW
        else core.git(
            repo,
            "log",
            "--first-parent",
            "-m",
            "--no-renames",
            "--relative",
            "--name-only",
            "--format=%x01%ct",
            f"--since={start}",
            "--",
            ".",
            timeout=10,
        )
    )
    times: dict[str, int] | None = None
    if log is not None:
        times, t = {}, 0
        for line in log.splitlines():
            if line.startswith("\x01"):
                t = int(line[1:]) if line[1:].isdigit() else 0
            elif line:
                times[line] = max(times.get(line, 0), t)
    if src is not None:
        src.logs[repo] = (start, times)
    return times


# ---------- coverage on a build, and the checks carried over to it
def carried_since(con, build, routes: Sequence[str] | None = None, src: Sources | None = None) -> dict[str, str]:
    """{route: since} for the pages (all, or `routes`) whose checks on earlier builds still count on `build`: since is
    the oldest such check under CARRY_DAYS old, and no file the code map ties to the page (source_changes: its rows and
    the backend rows of its calls) changed in git since then. Nothing for an unknown build, a page without a mapped
    source file, or a repo git can't read (or a slow git: core.GIT_SLOW), which counts as changed, as for settled().
    Source HEAD may be ahead of the deployed build, and the first run of a new deploy is what tells memory its build:
    a hint, like CHANGED SINCE LAST VISIT. Page states are never carried."""
    if not build or build == core.UNKNOWN:
        return {}
    oldest = {
        page: ts
        for page, ts in con.execute(
            f"SELECT page, min(ts) FROM coverage WHERE {CARRIED}{_pick(routes)} GROUP BY page",
            (build, carry_cutoff(), *core.HEURISTICS, *(routes or ())),
        )
        if ISO_RE.fullmatch(ts or "")  # source_changes skips any other: unchecked
    }
    repos = {p: {x["repo"] for x in codemap.codemap_rows(con, p) if x["src"]} for p in oldest}
    oldest = {p: ts for p, ts in oldest.items() if repos[p]}
    if not oldest:
        return {}
    changed, failed = source_changes(con, oldest, src)
    return {p: ts for p, ts in oldest.items() if p not in changed and not repos[p] & set(failed)}


@core.record
class PageCoverage:
    """One page's checks that count on a build, from page_coverage."""

    on_build: dict[str, list[str]]  # {heuristic: ['target:result', ...]} of the checks on the build itself
    tried: set[str]  # the heuristics a check tried, carried over or not (only blocked: untried)
    targets: set[str]  # the normalised targets an adversarial check named, carried over or not
    earlier: dict[str, list[str]]  # as on_build, of the checks carried over that no check on the build repeats
    builds: list[str]  # the builds of `earlier`


def _add(cov, c):
    cov.setdefault(c["heuristic"], []).append(f"{core.short(c['target'], 40)}:{core.short(c['result'], 12)}")


def _tried(cov):
    """A heuristic only blocked (e.g. needs --faults) is still untried: the next run may be able to do it."""
    return {h for h, t in cov.items() if any(not x.endswith(":blocked") for x in t)}


def page_coverage(con, build, carried: Mapping[str, str], routes: Sequence[str] | None = None):
    """{page: PageCoverage} on `build`, of `routes` (each listed, coverage or not) or of every page with coverage, from
    one read. Coverage from runs that couldn't read the build counts for a week, then it is retried. `carried`
    (carried_since): a page's checks on earlier builds from then on count too."""
    since = min(carried.values(), default=None)
    clause, params = (CARRIED, (build, since, *core.HEURISTICS)) if since else ("0", ())
    week = core.week_ago()
    rows: dict[str, list] = {r: [] for r in routes or ()}
    for c in con.execute(
        f"SELECT page, heuristic, target, result, build, ts, {ON_BUILD} AS now FROM coverage "
        f"WHERE ({ON_BUILD} OR {clause}){_pick(routes)} ORDER BY page, heuristic, result='pass', ts DESC",
        (build, week, build, week, *params, *(routes or ())),
    ):  # failures first
        if c["now"] or (c["page"] in carried and c["ts"] >= carried[c["page"]]):
            rows.setdefault(c["page"], []).append(c)
    return {page: _page_coverage(page_rows) for page, page_rows in rows.items()}


def _page_coverage(rows) -> PageCoverage:
    cov, every, targets, earlier, builds, here = {}, {}, set(), {}, set(), set()
    for c in rows:
        _add(every, c)
        if c["now"]:
            _add(cov, c)
            if c["result"] != "blocked":  # a blocked check repeats nothing; one on an unread build this week does
                here.add((c["heuristic"], c["target"]))
        if c["result"] != "blocked" and c["heuristic"] in ADVERSARIAL:
            targets.add(core.norm(c["target"]))
    for c in rows:  # carried over, and not checked again on this build
        if not c["now"] and (c["heuristic"], c["target"]) not in here:
            _add(earlier, c)
            builds.add(c["build"])
    return PageCoverage(cov, _tried(every), targets, earlier, sorted(builds))


def untested_rules(con, route, targets):
    """Labels of the page's code-map rules, then the linked server rules ('[server] <label>'), that no adversarial check
    named: target 'Speed limit field' covers rule 'speed', target 'date' doesn't cover 'start date'. A check of a server
    rule ('[server] POST /api/zones speed') doesn't cover the page's own field of that name."""
    out, seen = [], set()
    rows = [(x["label"], x["page"] == "*") for x in codemap.codemap_rows(con, route) if x["kind"] == "rule"]
    labels = [
        (re.sub(r"\s\(\d+\)$", "", label), server) for label, server in rows
    ]  # apply_codemap's 'speed (2)': one field
    server_words = {core.norm(label) for label, server in labels if server}
    for label, server in sorted(labels, key=lambda t: (t[1], t[0])):
        words = core.norm(label)

        def covers(t, server=server, words=words):
            if server:
                return f" {words} " in f" {t} "
            rest = f" {t} "
            for w in sorted(server_words - {words}, key=len, reverse=True):  # a longer server label holding these words
                if words in w:
                    rest = rest.replace(f" {w} ", " ")
            return not t.startswith("server ") and f" {words} " in rest

        if words and (server, words) not in seen and not any(covers(t) for t in targets):
            out.append(f"[server] {label}" if server else label)
        seen.add((server, words))
    return out


# ---------- FIXED bugs: their re-checks, and the ones settled
def rechecks(con, routes: Sequence[str] | None = None) -> dict[str, list]:
    """{page: [(hash, build, ts, the bug's fixed_ts or '')]} of every regression re-check of `routes` (None: every
    page) that wasn't blocked."""
    if routes is not None and not routes:
        return {}
    out: dict[str, list] = {}
    for x in con.execute(
        "SELECT page, lower(trim(target)) AS h, build, ts, coalesce((SELECT fixed_ts FROM bugs WHERE "
        "hash=lower(trim(coverage.target))), '') AS since FROM coverage WHERE heuristic='other:regression' AND "
        "result!='blocked'" + _pick(routes),
        tuple(routes or ()),
    ):
        out.setdefault(x["page"], []).append((x["h"], x["build"], x["ts"], x["since"]))
    return out


def rechecked_in(rows: Iterable, build) -> set[str]:
    """Hashes of the bugs some run re-checked on `build` since the bug was last marked FIXED (a re-check before a new
    fix checked the old one), from rechecks' rows."""
    week = core.week_ago()
    return {h for h, b, ts, since in rows if on_build(b, ts, build, week) and ts is not None and ts >= since}


def settled(con, src: Sources | None = None, routes: Sequence[str] | None = None) -> dict[str, dict]:
    """{page: {hash: build}} of the FIXED bugs of `routes` (None: every page) that need no more re-checks: re-checked
    (coverage `regression`, not blocked) since the fix on a known build other than the one the fix was marked on,
    never REGRESSED, and no file the code map ties to the page changed since that re-check (source_changes; a repo git
    can't read counts as changed). The build is the newest such re-check's."""
    if routes is not None and not routes:
        return {}
    rows = con.execute(
        "SELECT b.page AS page, b.hash AS hash, c.build AS build, c.ts AS ts FROM bugs b JOIN coverage c ON "
        "c.page=b.page AND lower(trim(c.target))=b.hash WHERE b.status='FIXED' AND coalesce(b.regressed_count, 0)=0 AND "
        "c.heuristic='other:regression' AND c.result!='blocked' AND coalesce(b.fixed_build, 'unknown') NOT IN "
        "('unknown', '') AND c.build IS NOT NULL AND c.build NOT IN ('unknown', b.fixed_build) AND "
        "c.ts >= coalesce(b.fixed_ts, '')" + _pick(routes, "b.page") + " ORDER BY c.ts",
        tuple(routes or ()),
    ).fetchall()
    newest: dict[str, dict] = {}  # {page: {hash: (build, ts)}}, in time order: the last one stays
    for x in rows:
        newest.setdefault(x["page"], {})[x["hash"]] = (x["build"], x["ts"])
    out: dict[str, dict] = {}
    for page, bugs in newest.items():
        changed: dict[str, bool] = {}
        for h, (build, ts) in bugs.items():
            if ts not in changed:
                files, failed = source_changes(con, {page: ts}, src)
                changed[ts] = bool(files.get(page) or failed)
            if not changed[ts]:
                out.setdefault(page, {})[h] = build
    return out


def unrechecked(fixed: Iterable[str], recheck_rows: Iterable, settled_bugs: Mapping[str, str], build) -> int:
    """How many of `fixed` (hashes) no re-check on `build` (rechecks' rows of the page) or settling (settled's bugs of
    the page) cleared."""
    checked = rechecked_in(recheck_rows, build) | set(settled_bugs)
    return sum(h.lower() not in checked for h in fixed)


# ---------- in-page states and endpoints no run reached
def states_by_page(con, routes: Sequence[str] | None = None) -> dict[str, list]:
    """{page: its page_states rows, newest first} of `routes` (None: every page), as due_states reads them."""
    out: dict[str, list] = {}
    for x in con.execute(
        "SELECT page, state_key, trigger, status, build, ts FROM page_states WHERE 1"
        + _pick(routes)
        + " ORDER BY ts DESC, rowid",
        tuple(routes or ()),
    ):
        out.setdefault(x["page"], []).append(x)
    return out


def due_states(con, route, build, states=None):
    """The page's in-page states not opened on `build` (newest first): what the card's UNVISITED STATES and `gaps` count.
    A state that deletes, removes or signs out is never listed: opening it is no check; nor a menu's item, which an
    older map saved (core.MENU_ITEM). `states`: states_by_page."""
    week = core.week_ago()
    rows = (states if states is not None else states_by_page(con, [route])).get(route, ())
    return [
        x
        for x in rows
        # a run that couldn't read the build confirmed it for a week, as with locators (on an unread build too): else,
        # with a recorded build, every visited state is due again on every run
        if not (x["status"] == "visited" and on_build(x["build"], x["ts"], build, week))
        and not core.SKIP_LINK_RE.search(f"{x['state_key']} {x['trigger'] or ''}")
        and not x["state_key"].startswith(core.MENU_ITEM)
    ]


def observed_by_route(con, routes=None):
    """{route: [observed_endpoints rows]} of `routes` (all when None)."""
    out: dict[str, list] = {}
    for x in con.execute(
        "SELECT route, method, path, status_class, build, ts FROM observed_endpoints WHERE 1"
        + _pick(sorted(routes) if routes is not None else None, "route"),
        sorted(routes or ()),
    ):
        out.setdefault(x["route"], []).append(x)
    return out


def unexercised_apis(con, route, build, bound=None, observed=None):
    """['METHOD /path'] the page's code maps (a frontend `api` row, its module and shell routes included, a tab's
    screen's) that no run observed on `build` (writes first). Empty for a page with no observed call on this build at
    all: without a request log nothing is known, which isn't a gap. `observed`: observed_by_route, read once."""
    group = codemap.page_group(con, route, bound)
    mapped = codemap.group_calls(con, codemap.code_group(con, route, bound))  # a tab's are its screen's
    if not mapped or not build:
        return []
    if observed is None:
        observed = observed_by_route(con, group)
    week = core.week_ago()
    seen = {
        codemap.api_ref(f"{x['method']} {x['path']}")
        for r in group
        for x in observed.get(r, ())
        if on_build(x["build"], x["ts"], build, week)
    }
    todo = sorted(
        (c for c in mapped if seen and not any(codemap.same_call(c, o) for o in seen)),
        key=lambda c: (c[0] not in codemap.WRITE_METHODS, c[1], c[0]),
    )
    return [f"{m} /{p}" if m else f"/{p}" for m, p in todo]
