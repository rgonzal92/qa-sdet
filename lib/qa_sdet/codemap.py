"""The stored code map: apply, card block, `code`, forget."""

import functools
import json
import os
import re
from pathlib import Path

from . import core, scrub

# ---------- code map: routes, locators, rules and endpoints read from the app's source ----------
CODEMAP_AREAS = ("frontend", "backend", "tests")  # one qa-mapper agent per area
CODEMAP_KINDS = ("route", "locator", "rule", "api")
CODEMAP_PAGE_CAP = 200  # rows per page and source folder, route rows not counted; page '*' (the backend) is exempt


def route_pages_by_file(con, repo):
    """{src: {pages}} for the files that define routes (frontend route rows)."""
    out = {}
    for src, page in con.execute(
        "SELECT src, page FROM codemap WHERE repo=? AND kind='route' AND area='frontend' AND page!='*'", (repo,)
    ):
        out.setdefault(src, set()).add(page)
    return out


def file_hashes(con, area, repo):
    """{file: sha1 of its content when last mapped} for one area of one repo."""
    try:
        h = json.loads(core.meta(con, f"codemap_hashes:{area}:{repo}") or "{}")
        return h if isinstance(h, dict) else {}
    except ValueError:
        return {}


def set_file_hashes(con, area, repo, hashes):
    core.set_meta(con, f"codemap_hashes:{area}:{repo}", json.dumps(dict(sorted(hashes.items()))))


def _waiting(con, area, repo):
    """{file: sha1 of its content when listed} a scan listed for one area of one repo whose map has not landed yet. The
    hashes live here, not in the mapper's scan file (most of its bytes, and the mapper never reads them). An older
    plugin's list of files: each hash '' (unknown)."""
    try:
        w = json.loads(core.meta(con, f"codemap_waiting:{area}:{repo}") or "{}")
    except ValueError:
        return {}
    if isinstance(w, list):
        return {str(x): "" for x in w}
    return {str(k): str(v) for k, v in w.items()} if isinstance(w, dict) else {}


def set_waiting(con, area, repo, files):
    """files: {file: sha1 when listed}."""
    if files:
        core.set_meta(con, f"codemap_waiting:{area}:{repo}", json.dumps(dict(sorted(files.items()))))
    else:
        con.execute("DELETE FROM meta WHERE key=?", (f"codemap_waiting:{area}:{repo}",))


def drop_code_only_pages(con):
    """Pages that exist only because of the code map, once their rows are gone (a route removed from the code). A page
    a run's link named (a transition target, not visited yet) is known from the run: it stays."""
    con.execute(
        "DELETE FROM pages WHERE build IS NULL AND route NOT IN (SELECT page FROM codemap) "
        "AND route NOT IN (SELECT to_route FROM transitions) "
        "AND route NOT IN (SELECT page FROM facts) AND route NOT IN (SELECT page FROM locators) "
        "AND route NOT IN (SELECT page FROM coverage) AND route NOT IN (SELECT coalesce(page,'') FROM bugs)"
    )


DEV_SEGMENTS = frozenset({"mock", "mocks", "dev", "sandbox", "playground", "demo", "storybook", "test"})


def dev_route(route, cfg):
    """Whether a route is a mock or dev page, never a product page: one of its path segments, whole and in any case, is
    in DEV_SEGMENTS or the config's `devRoutes.segments` (`/dev/tools` and `/#/Mock/list` are; `/demos` and
    `/developer` are not), and `devRoutes.keep` lists neither the route nor one above it."""
    dev = cfg.get("devRoutes") if isinstance(cfg.get("devRoutes"), dict) else {}
    r = core.norm_route(route).lower()
    segments = DEV_SEGMENTS | {x.strip("/#!").lower() for x in core.strs(dev, "segments")}  # "/internal" too
    if not segments.intersection(re.split(r"[/#!]+", r)):
        return False
    keep = [k for k in (core.norm_route(x).lower() for x in core.strs(dev, "keep")) if k]
    return not any(r == k or r.startswith(k + "/") for k in keep)


def _dev_rules(cfg):
    """The config's devRoutes as sorted, lower-cased lists, for comparing one scan's rules with the last one's."""
    dev = cfg.get("devRoutes") if isinstance(cfg.get("devRoutes"), dict) else {}
    keep = {k for k in (core.norm_route(x).lower() for x in core.strs(dev, "keep")) if k}
    return {"segments": sorted({x.lower() for x in core.strs(dev, "segments")}), "keep": sorted(keep)}


def dev_routes_loosened(con, cfg):
    """Whether the config's devRoutes lets routes through that the last scan dropped (a `keep` added, a segment taken
    out): their rows are gone and their files count as mapped, so only a full pass brings them back. Notes the rules for
    the next scan. False when no scan noted any before."""
    rules, old = _dev_rules(cfg), core.meta(con, "codemap_devroutes")
    core.set_meta(con, "codemap_devroutes", json.dumps(rules))
    try:
        was = json.loads(old) if old else None
    except ValueError:
        was = None
    if not isinstance(was, dict):
        return False
    return bool(
        set(rules["keep"]) - set(core.strs(was, "keep")) or set(core.strs(was, "segments")) - set(rules["segments"])
    )


def drop_dev_routes(con, cfg):
    """Delete every code-map row on a mock or dev route (dev_route): a mapper stored it before, or the config named its
    segment since. Returns those routes, sorted."""
    routes = sorted(
        {p for (p,) in con.execute("SELECT DISTINCT page FROM codemap WHERE page!='*'") if dev_route(p, cfg)}
    )
    con.executemany("DELETE FROM codemap WHERE page=?", [(r,) for r in routes])
    return routes


def _row_src(repo, file):
    """'src/x.tsx' from 'src/x.tsx:12', './src/x.tsx' or '<repo>/src/x.tsx:12'."""
    rel = re.sub(r":\d[\d:-]*$", "", str(file or "").strip()[:500])  # capped, no backtracking
    if os.path.isabs(rel) and rel.startswith(repo.rstrip("/") + "/"):
        rel = rel[len(repo.rstrip("/")) + 1 :]
    return rel[2:] if rel.startswith("./") else rel


def load_scan(cm, f):
    """The scan-<area>[-<n>].json next to code-map-<area>[-<n>].json `f` (the file the map `cm` was read from), checked
    against the map: same scan_id and area. Raises ValueError."""
    if not isinstance(cm, dict):
        raise ValueError("code-map must be an object")
    area = cm.get("area")
    if area not in CODEMAP_AREAS:
        raise ValueError(f"'area' must be one of {', '.join(CODEMAP_AREAS)}")
    m = re.fullmatch(r"code-map-(\w+(?:-\d+)?)\.json", Path(f).name)
    scan_path = Path(f).with_name(f"scan-{m.group(1) if m else area}.json")
    try:
        scan = json.loads(scan_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"{scan_path.name} is missing or unreadable ({e}); run qa-mem codemap-scan first") from e
    if not isinstance(scan, dict) or (scan.get("repos") is not None and not isinstance(scan.get("repos"), list)):
        raise ValueError(f"{scan_path.name} is not a scan file; run qa-mem codemap-scan again")
    if cm.get("scan_id") != scan.get("scan_id"):
        raise ValueError(
            f"scan_id {cm.get('scan_id')!r} doesn't match {scan_path.name} ({scan.get('scan_id')!r}): "
            "the map is from an older scan; map the current scan file"
        )
    if scan.get("area") != area:
        raise ValueError(f"area {area!r} doesn't match {scan_path.name} ({scan.get('area')!r})")
    return scan


def _placeable_rows(rows, with_files, repos, read, area, cfg):
    """(rows that can be stored, each with its repo, kind, label and source file; {why dropped: count}). cfg: the
    config, for its `devRoutes`."""
    kept, dropped = [], {}
    for x in rows:
        raw_repo = str(x.get("repo") or "").rstrip("/")
        repo = (
            os.path.realpath(os.path.expanduser(raw_repo))
            if raw_repo
            else (with_files[0] if len(with_files) == 1 else "")
        )
        kind, label = str(x.get("kind") or "").lower(), core.cap(x.get("label"))[:120]
        src = _row_src(repo, x.get("file")) if repo else ""
        page_raw = str(x.get("page") or "*").strip()
        why = (
            "unknown repo"
            if repo not in repos
            else "unknown kind"
            if kind not in CODEMAP_KINDS
            else "no label"
            if not label
            else "file not in the scan"
            if src not in read[repo]
            else "route outside frontend"
            if kind == "route" and (area != "frontend" or page_raw in ("*", ""))
            else "page * outside backend (no card shows it)"
            if area != "backend" and page_raw in ("*", "")
            else "mock or dev route (devRoutes)"
            if page_raw != "*" and dev_route(page_raw, cfg)
            else None
        )
        if why:
            dropped[why] = dropped.get(why, 0) + 1
        else:
            kept.append((x, repo, kind, label, src))
    return kept, dropped


def apply_codemap(con, cm, scan, ts=None):
    """Upsert the rows of a code map (a qa-mapper's, or one built in memory like the shell menu's), using its scan for
    the repos, commits and which files were read. Rows from re-read or deleted files replace their old rows. A map
    whose rows don't fit the scan (wrong repo or file paths) is rejected, so the mapper is told and nothing is lost.
    Returns {reason: count} of the rows dropped."""
    ts = ts or core.now()
    area = cm.get("area")
    repos = {}
    for r in scan.get("repos") or []:
        path = r.get("path") if isinstance(r, dict) else None
        if isinstance(path, str) and os.path.isabs(path) and os.path.isdir(path):
            repos[os.path.realpath(path)] = {**r, "files": core.strs(r, "files"), "deleted": core.strs(r, "deleted")}
    rows = core.dicts(cm, "rows")
    for x in rows:
        for fld in ("page", "kind", "label", "value", "file", "repo"):
            core.txt(x.get(fld), f"rows.{fld}")
    with_files = [p for p, r in repos.items() if r.get("files")]
    read = {path: set(r.get("files") or []) for path, r in repos.items()}
    kept, dropped = _placeable_rows(rows, with_files, repos, read, area, core.config())
    path_drops = dropped.get("unknown repo", 0) + dropped.get("file not in the scan", 0)
    if path_drops:  # rows that can't be placed would be lost for good (their files count as read): have them fixed
        bad = sorted({str(x.get("file")) for x in rows if not any(x is k[0] for k in kept)})[:5]
        raise ValueError(
            f"{path_drops} of {len(rows)} rows have a repo or file that isn't in the scan file "
            f"(e.g. {bad}); every row's repo and file must be one listed there, relative to repos[].path. "
            "Only the mapper whose out= is this file fixes it; others ignore this"
        )
    with con:
        for path, r in repos.items():
            if r.get("full"):
                con.execute("DELETE FROM codemap WHERE repo=? AND area=?", (path, area))
            else:
                for rel in (r.get("files") or []) + (r.get("deleted") or []):
                    con.execute("DELETE FROM codemap WHERE repo=? AND area=? AND src=?", (path, area, rel))
        pages, placed = set(), set()
        for x, repo, kind, label, src in kept:
            raw_page = str(x.get("page") or "*").strip()
            page = "*" if raw_page in ("*", "") else (core.norm_route(raw_page) or "/")
            value = core.cap(x.get("value"))
            # a config row like 'jwt.secret' = '...' (redact_json keys on `name`; code-map rows use `label`)
            ident = re.split(r"[\s./:\[\]]+", label.strip())[-1] if label.strip() else ""
            # only a bare token is a secret (12+ letters and digits): 'min 8, max 64', 'string|min:8', 'digits:6',
            # 'z.string().min(8)' and 'POST /api/auth/reset-password' are rules and endpoints, the map itself
            named = scrub.SECRET_NAME_RE.match(ident) or re.search(
                rf"(?i)\b(?:{scrub.SECRET_KEYS})\b", label
            )  # 'Mapbox API key'
            if (
                kind == "rule"
                and named
                and re.fullmatch(r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9._~+-]{12,}", value.strip())
                and not re.match(r"(?i)(min|max|len|required|pattern)", value.strip())
            ):
                value = "[REDACTED]"
            n, base_label = 2, label  # two rows of one file under one label: both kept
            while (page, kind, label, repo, src) in placed:
                label, n = f"{base_label[:114]} ({n})", n + 1
            placed.add((page, kind, label, repo, src))
            con.execute(
                "INSERT OR REPLACE INTO codemap(page,kind,label,value,file,repo,area,src,ts) VALUES(?,?,?,?,?,?,?,?,?)",
                (page, kind, label, value, core.cap(x.get("file")), repo, area, src, ts),
            )
            if page != "*":  # cards and page-name lookups resolve it, whichever kind of row named the page
                pages.add(page)
                # a page only the code knows (no build) takes its current route label: a renamed menu title moves
                con.execute(
                    "INSERT INTO pages(route, name) VALUES(?,?) ON CONFLICT(route) DO UPDATE SET name=CASE WHEN "
                    "pages.build IS NULL THEN coalesce(excluded.name, name) ELSE coalesce(name, excluded.name) END",
                    (page, label if kind == "route" else None),
                )
        for page in pages:  # page '*' holds the whole backend: never capped; route rows are never evicted
            # nor counted: a route added to a full page (a shell menu path) must not push out another file's locator.
            # Per source folder: a second checkout's rows (a worktree at the deployed tag) pushed out the first one's
            # older rows when both counted as one (found live: 638 rows gone after the worktree was forgotten)
            for path in repos:
                con.execute(
                    "DELETE FROM codemap WHERE page=? AND repo=? AND kind!='route' AND rowid NOT IN (SELECT rowid FROM "
                    "codemap WHERE page=? AND repo=? AND kind!='route' ORDER BY ts DESC, kind='api' DESC, rowid LIMIT ?)",
                    (page, path, page, path, CODEMAP_PAGE_CAP),
                )
        for path, r in repos.items():
            files, gone = set(r.get("files") or []), set(r.get("deleted") or [])
            stored, listed = file_hashes(con, area, path), _waiting(con, area, path)
            hashes = {} if r.get("full") else {k: v for k, v in stored.items() if k not in gone}
            # the hash a file had when the scan listed it (a map built in memory brings its own); a map written again
            # after it landed keeps the one it stored then; none known: '' (the next scan lists the file again)
            given = g if isinstance(g := r.get("hashes"), dict) else {}
            hashes.update({rel: str(given.get(rel) or listed.get(rel) or stored.get(rel) or "") for rel in files})
            set_file_hashes(con, area, path, hashes)
            # a chunked area is at the scan's commit once every chunk landed, not when the first one does
            waiting = {rel: h for rel, h in listed.items() if rel not in files}
            set_waiting(con, area, path, waiting)
            if core.COMMIT_RE.fullmatch(str(r.get("commit") or "")) and not waiting:
                core.set_meta(con, f"codemap_commit:{area}:{path}", r["commit"])
        drop_code_only_pages(con)
    return dropped


def _codemap_behind(con, rows):
    """'<sha>' or '<sha>, 12 commits behind' for the repos these rows came from (a card's backend rows included);
    one note per repo when several. Only commits that touch the mapped folder count."""
    notes, counted = {}, {}  # counted: areas of one repo mapped at one commit share a single git call
    for repo, area in sorted({(x["repo"], x["area"]) for x in rows}):
        commit = core.meta(con, f"codemap_commit:{area}:{repo}")
        if commit is None or not core.COMMIT_RE.fullmatch(commit):
            continue
        if (repo, commit) not in counted:
            # a card is read on every page: a slow or hung git (network share) costs 2 s once, then counts are left out
            counted[repo, commit] = (
                ""
                if core.GIT_SLOW
                else (
                    core.git(repo, "rev-list", "--count", "--end-of-options", f"{commit}..HEAD", "--", ".", timeout=2)
                    or ""
                ).strip()
            )
        behind = counted[repo, commit]
        n = int(behind) if behind.isdigit() else 0
        if repo not in notes or n > notes[repo][0]:  # areas of one repo: the furthest behind
            notes[repo] = (n, commit[:7] + (f", {n} commits behind" if n else ""))
    if len(notes) > 1:
        return "; ".join(f"{os.path.basename(repo)} {note}" for repo, (_, note) in sorted(notes.items()))
    return next(iter(notes.values()))[1] if notes else "not from git"


HTTP_METHODS = r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
# a whole fetch call: one string literal, then at most an inline options object (one level of nesting)
FETCH_CALL_RE = re.compile(r"\bfetch\(\s*(['\"`])[^'\"`]*\1\s*(,\s*\{(?:[^{}]|\{[^{}]*\})*\})?\s*\)")


def api_ref(text):
    """(METHOD or '', 'api/zones/:id') from 'POST /api/zones/{id:int}', "fetch(`${BASE}/zones/${encodeURIComponent(id)}`)",
    "'/api/zones/' + id", 'https://h/api/x', "api.get('zones')": the lowercase shape a frontend call and a backend route
    share. ('', '') when there is no path. The method is '' (any) when the text doesn't show it. Any value is read as
    its text (a code-map value may be JSON); each text is parsed once a process (_api_ref)."""
    return _api_ref(str(text or "").strip()[:500])


@functools.lru_cache(maxsize=4096)  # a card or gaps call asks about the same endpoints again and again
def _api_ref(t):
    m = re.match(rf"({HTTP_METHODS})\s", t, re.I) or re.search(rf"\.({HTTP_METHODS})\s*(?:<[^()]*?>)?\s*\(", t, re.I)
    m = m or re.search(rf"\bmethod\s*:\s*['\"`]({HTTP_METHODS})['\"`]", t, re.I)  # fetch(u, {method: 'PUT'})
    method = m.group(1).upper() if m else ""  # a leading verb or a client call, never a word inside the path
    call = None if method else FETCH_CALL_RE.search(t)
    if call and not re.search(r"\bmethod\b", call.group(0)):
        method = "GET"  # fetch's default; a cut snippet or options in a variable may hide the method: left open
    t = re.sub(r"https?://[^/\s'\"`]+", "", t)  # scheme and host
    t = re.sub(r"(^|['\"`(\s])\$\{[^}]*\}/", r"\1/", t)  # a leading ${BASE}/ style prefix, whatever it is called
    t = re.sub(r"\$\{[^}]*\}", ":id", t)  # other template expressions are values: ${id}, ${encodeURIComponent(id)}
    t = re.sub(r"\{(\w+)(:[^}]*)?\}", r"{\1}", t)  # typed params: {id:int}, {id:guid}
    t = re.sub(r"(:\w+)\([^)]*\)", r"\1", t)  # :id(\d+)
    t = re.sub(r"(['\"`])\s*\+\s*[^'\"`+]+?\s*\+\s*['\"`]", ":id", t)  # '/a/' + id + '/b' -> '/a/:id/b'
    t = re.sub(r"(['\"`])\s*\+\s*[\w.()]+", r":id\1", t) if re.search(r"/['\"`]\s*\+", t) else t  # '/api/zones/' + id
    m = (
        re.search(r"(?:^|[\s'\"`(])/?((?:[\w.{}$:\[\]<>-]+/)+[\w.{}$:\[\]<>-]+)", t)
        or re.search(rf"(?:^(?:{HTTP_METHODS})\s+/|['\"`]/)([\w.-]+)", t, re.I)
        or re.search(rf"\.(?:{HTTP_METHODS})\s*(?:<[^()]*?>)?\s*\(\s*['\"`]/?([\w.-]+)['\"`]", t, re.I)
    )  # api.get('zones')
    if not m:
        return method, ""
    path = re.sub(r"\.(json|xml)$", "", m.group(1).split("?")[0].strip("/"))
    segs = [
        seg
        if seg.lower() in ("[controller]", "[action]")
        else ":id"
        if re.fullmatch(r"\{\w+\}|:\w+|\d+|\[\.{0,3}\w+\]|<[^>]+>", seg)
        else seg
        for seg in path.replace(":id:id", ":id").split("/")
        if seg
    ]
    return method, "/".join(segs).lower()


API_BASE_SEG_RE = re.compile(r"api|rest|v\d+(\.\d+)?|[\w-]+-api|api-[\w-]+")


def _same_endpoint(a, b):
    """Two call shapes name one endpoint: equal, or the longer only adds base segments in front (api/zones = zones,
    api/v1/zones = v1/zones); never a router-relative tail (:id/status) or another resource (api/admin/zones)."""
    if a == b:
        return True
    short, long = sorted((a.split("/"), b.split("/")), key=len)
    extra = len(long) - len(short)
    return (
        extra > 0
        and short[0] != ":id"
        and long[extra:] == short
        and all(API_BASE_SEG_RE.fullmatch(x) for x in long[:extra])
    )


def _called(rows):
    """{(METHOD or '', path)} of the frontend `api` rows among `rows`: the endpoints a page calls."""
    called = set()
    for x in rows:
        if x["kind"] == "api":
            ref = api_ref(x["value"])
            ref = ref if ref[1] else api_ref(x["label"])
            if ref[1]:
                called.add(ref)
    return called


def same_call(a, b):
    """Two (method, path) refs name one call: same endpoint, and same method when both name one (a call written
    without a method matches any)."""
    return _same_endpoint(a[1], b[1]) and (not a[0] or not b[0] or a[0] == b[0])


MODULE_RE = re.compile(r"module\s*(.*?)\s*at\s+(\S+)")


def _area_swaps(bound):
    """{module area: shell area} as segment tuples, from the menu's bindings: an item's module path and shell path that
    share their end (/admin/x-admin/zones and /admin/x/zones) show the area the shell serves the module's routes under,
    and an item bound at an area root (/admin/x to /admin/x-admin, found live) is that area itself. An area two items
    swap differently names no rule."""
    seen: dict[tuple, set] = {}
    for shell, (_, module) in bound.items():
        s, m = shell.strip("/").split("/"), module.strip("/").split("/")
        k = 0
        while k < min(len(s), len(m)) and s[-1 - k] == m[-1 - k]:
            k += 1
        if m[: len(m) - k] and s[: len(s) - k] != m[: len(m) - k]:
            seen.setdefault(tuple(m[: len(m) - k]), set()).add(tuple(s[: len(s) - k]))
    return {area: next(iter(shells)) for area, shells in seen.items() if len(shells) == 1}


def module_bindings(con):
    """{shell route: (module id, module page)} from the app shell menu's route rows (`module m1 at /m/daily`): the shell
    path users open and the page its module is mounted at. A module route no menu item names is bound at its area's
    shell path, as the menu's items swap it (_area_swaps; found live: /admin/x-admin/... answers 404, the shell serves
    it at /admin/x/...), with no module id. One hop: a module that is itself a shell route is not chained."""
    out = {}
    for x in con.execute(
        "SELECT page, value FROM codemap WHERE kind='route' AND value LIKE 'module %at %' ORDER BY page"
    ):
        m = MODULE_RE.fullmatch(x["value"])
        target = core.norm_route(m.group(2)) if m else ""
        if m and target and target != x["page"]:
            out.setdefault(x["page"], (m.group(1), target))
    swaps = _area_swaps(out)
    if not swaps:
        return out
    mounted = {m for _, m in out.values()}
    for (page,) in con.execute(
        "SELECT DISTINCT page FROM codemap WHERE area='frontend' AND page != '*' ORDER BY page"
    ):  # a page with locator rows and no route row of its own too (found live)
        parts = page.strip("/").split("/")
        area = max((a for a in swaps if tuple(parts[: len(a)]) == a), key=len, default=None)
        if area and page not in out and page not in mounted:
            out.setdefault("/" + "/".join([*swaps[area], *parts[len(area) :]]), ("", page))
    return out


def shell_home(con, route):
    """(repo, folder) of the shell menu file that binds `route` to a module, or None for a page no menu binds. The
    folder is the shell's own source ('' when the menu sits at the top of the repo, or in its public/ folder there):
    a row from outside it is the module's."""
    row = con.execute(
        "SELECT repo, src FROM codemap WHERE page=? AND kind='route' AND value LIKE 'module %at %' LIMIT 1", (route,)
    ).fetchone()
    if not row:
        return None
    folder = os.path.dirname(row["src"])
    if os.path.basename(folder) in ("public", "static", "assets", "config"):
        folder = os.path.dirname(folder)
    return row["repo"], folder


def module_target(con, route):
    """The module page mounted at this shell route, or None."""
    return (module_bindings(con).get(route) or (None, None))[1]


def shell_alias(con, module_route):
    """The shell routes that mount this module page (users open these, never the module path)."""
    return sorted(s for s, (_, m) in module_bindings(con).items() if m == module_route)


def pattern_page(con, route):
    """The code-map route pattern a route with no rows of its own is an instance of, or None: the most specific one it
    matches segment by segment (a `:param` takes any one segment), as long as the route or one parameter longer (a
    tab left out: /x/y/:id is /x/y/:id/:tab). Found live: rows kept under /x/y/:id/:id, and runs on
    /x/y/:id/history that found none."""
    parts = route.strip("/").split("/")
    best = None
    for (page,) in con.execute("SELECT DISTINCT page FROM codemap WHERE instr(page, ':') AND page != ?", (route,)):
        pat = page.strip("/").split("/")
        if len(pat) == len(parts) + 1 and pat[-1].startswith(":"):
            pat_, extra = pat[:-1], 1
        elif len(pat) == len(parts):
            pat_, extra = pat, 0
        else:
            continue
        if all(p == r or p.startswith(":") for p, r in zip(pat_, parts)) and any(not p.startswith(":") for p in pat_):
            rank = (extra, sum(p.startswith(":") for p in pat_), page)  # same length first, then the fewest params
            best = min(best, (rank, page)) if best else (rank, page)
    return best[1] if best else None


def screen_of(con, route):
    """The route pattern whose code-map rows `route` takes (codemap_rows), or None: the screen a tab route is a tab of.
    Runs save what they learn under the route they opened, so the pattern's own page may hold more of that screen."""
    if route == "*":
        return None
    module = module_target(con, route)
    if con.execute("SELECT 1 FROM codemap WHERE page IN (?,?) LIMIT 1", (route, module or route)).fetchone():
        return None
    return pattern_page(con, route)


def codemap_rows(con, route):
    """This page's rows (a shell route's include its module page's) plus the backend rows ('*') for the endpoints its
    frontend calls (same path; same method when both sides name one). A route with no rows of its own takes those of
    the route pattern it is an instance of (pattern_page)."""
    module = module_target(con, route) if route != "*" else None
    rows = con.execute(
        "SELECT page,kind,label,value,file,repo,area,src FROM codemap WHERE page IN (?,?) ORDER BY kind, label",
        (route, module or route),
    ).fetchall()
    if not rows and route != "*" and (pattern := pattern_page(con, route)):
        return codemap_rows(con, pattern)
    called = _called(rows)
    if called and route != "*":
        for x in con.execute(
            "SELECT page,kind,label,value,file,repo,area,src FROM codemap WHERE page='*' AND kind IN ('api','rule') "
            "ORDER BY kind, label"
        ):
            ref = api_ref(x["label"])
            ref = ref if ref[1] else api_ref(x["value"])
            if ref[1] and any(same_call(ref, c) for c in called):
                rows.append(x)
    return rows


APP_WIDE_CALLERS = 5


def page_group(con, route, bindings=None):
    """The routes that are one page: a shell route with its module page, a module page with its shell routes."""
    bound = module_bindings(con) if bindings is None else bindings
    group = {route} | {s for s, (_, m) in bound.items() if m == route}
    return group | ({bound[route][1]} if route in bound else set())


def code_group(con, route, bindings=None):
    """page_group, and for a route with no code-map rows of its own (a tab: screen_of) its screen's too: the routes
    whose rows are this page's code (codemap_rows), for what the card derives from its calls and component files."""
    group = page_group(con, route, bindings)
    screen = screen_of(con, route) if route != "*" else None
    return group | page_group(con, screen, bindings) if screen else group


def _with_aliases(pages, bound):
    """`pages` plus the shell routes of every module page among them: a bug or a run names whichever the user opened."""
    return sorted(set(pages) | {s for s, (_, m) in bound.items() if m in pages})


def _calls_by_page(con):
    """{page: {(METHOD or '', path)}} for every frontend page's `api` rows."""
    rows = {}
    for x in con.execute("SELECT page,kind,label,value FROM codemap WHERE kind='api' AND page!='*'"):
        rows.setdefault(x["page"], []).append(x)
    return {page: _called(r) for page, r in rows.items()}


def group_calls(con, group):
    return _called(
        con.execute(
            f"SELECT kind,label,value FROM codemap WHERE kind='api' AND page IN ({','.join('?' * len(group))})",
            sorted(group),
        )
    )


def sharing_pages(con, route):
    """Other pages whose frontend calls an endpoint this page calls: a bug in that endpoint may show on both."""
    bound = module_bindings(con)
    group = code_group(con, route, bound)
    mine = group_calls(con, group) if route != "*" else set()
    if not mine:
        return []
    theirs = {page: refs for page, refs in _calls_by_page(con).items() if page not in group}
    out = set()
    for ref in mine:
        pages = {page for page, refs in theirs.items() if any(same_call(ref, c) for c in refs)}
        # shortcut: an endpoint more than APP_WIDE_CALLERS other pages call (session, config) links nothing, or every
        # card would list every bug; upgrade to per-endpoint bug links if real shared bugs get missed
        if len(pages) <= APP_WIDE_CALLERS:
            out |= pages
    return _with_aliases(out, bound)


def callers(con, ref):
    """Every page whose frontend calls this exact endpoint ((METHOD or '', path)), however many do: the pages a bug of
    that endpoint may show on."""
    return {page for page, refs in _calls_by_page(con).items() if any(same_call(ref, c) for c in refs)}


def shown(con, pages):
    """The routes users open for `pages`: a module page is its shell route."""
    return _shown(pages, module_bindings(con))


def _shown(pages, bound):
    """The routes users open for `pages`: a module page is its shell route."""
    shell = {}
    for s, (_, m) in sorted(bound.items()):
        shell.setdefault(m, s)
    return sorted({shell.get(p, p) for p in pages})


# ---------- the graph: which pages a change on one page reaches ----------
WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
GENERIC_RESOURCES = {"graphql", "rpc", "batch", "health", "me", "config"}  # utility endpoints: every page calls them
RESOURCE_FANOUT = 12  # a resource more pages than this call links nothing
COMPONENT_FANOUT = 15  # a component file more pages than this render is chrome (a layout, the menu), not a neighbour


def resource_root(path):
    """'api/zones' from 'api/zones/:id/history': the path before its first id. '' when there is none (a path that
    starts with an id) or it is a utility endpoint (graphql, me, config...)."""
    segs = []
    for seg in path.split("/"):
        if seg == ":id":
            break
        segs.append(seg)
    named = list(segs)
    while named and API_BASE_SEG_RE.fullmatch(named[0]):
        named.pop(0)
    return "/".join(segs) if named and named[0] not in GENERIC_RESOURCES else ""


def resource_links(con, calls, group=()):
    """{producers, consumers, siblings}: pages (a list of {route, why}) that call the resource roots of `calls`
    ((METHOD or '', path) refs), apart from the pages in `group`. For a page that writes the resource: its readers are
    consumers (they show what it writes) and its other writers siblings (the same record, edited elsewhere). For a page
    that only reads it: the writers are producers."""
    bound = module_bindings(con)
    roots = {}
    for method, path in calls:
        if root := resource_root(path):
            roots.setdefault(root, set()).add(method)
    out = {"producers": {}, "consumers": {}, "siblings": {}}
    by_page = {p: refs for p, refs in _calls_by_page(con).items() if p not in group}
    for root, methods in roots.items():
        called = {
            p: [(m, path) for m, path in refs if (r := resource_root(path)) and _same_endpoint(r, root)]
            for p, refs in by_page.items()
        }
        called = {p: refs for p, refs in called.items() if refs}
        if len(called) + bool(group) > RESOURCE_FANOUT:
            continue
        writes = bool(methods & set(WRITE_METHODS))
        for page, refs in called.items():
            wrote = [f"{m} {path}" for m, path in refs if m in WRITE_METHODS]
            read = [f"{m or 'GET'} {path}" for m, path in refs if m not in WRITE_METHODS]
            if writes and wrote:
                out["siblings"][page] = wrote[0]
            elif writes and read:
                out["consumers"][page] = read[0]
            elif wrote:
                out["producers"][page] = wrote[0]
    result = {}
    for kind, found in out.items():
        shown = {}
        for page, why in sorted(found.items()):
            shown.setdefault(_shown({page}, bound)[0], why)
        result[kind] = [{"route": r, "why": w} for r, w in shown.items()]
    for kind in ("consumers", "producers"):  # a page listed once: as a sibling when it writes too
        result[kind] = [x for x in result[kind] if x["route"] not in {y["route"] for y in result["siblings"]}]
    return result


def resource_neighbors(con, route):
    """resource_links of what this page (a shell route with its module page, a tab its screen) calls."""
    group = code_group(con, route)
    return resource_links(con, group_calls(con, group) if route != "*" else set(), group)


def component_neighbors(con, route):
    """Pages whose frontend rows (locators, rules) come from a component file this page's rows come from too, as
    [{route, why: <file>}]; a file on more than COMPONENT_FANOUT pages is app chrome and links nothing."""
    bound = module_bindings(con)
    group = code_group(con, route, bound)
    where = "area='frontend' AND kind IN ('locator','rule') AND src!='' AND page!='*'"
    found = {}
    for repo, src in (
        con.execute(
            f"SELECT DISTINCT repo, src FROM codemap WHERE {where} AND page IN ({','.join('?' * len(group))})",
            sorted(group),
        ).fetchall()
        if route != "*"
        else []
    ):
        pages = {
            p
            for (p,) in con.execute(
                f"SELECT DISTINCT page FROM codemap WHERE {where} AND repo=? AND src=?", (repo, src)
            )
        }
        if 2 <= len(pages) <= COMPONENT_FANOUT:
            for page in _shown(pages - group, bound):
                found.setdefault(page, src)
    return [{"route": r, "why": w} for r, w in sorted(found.items())]


def codemap_block(con, route, shown, first=(), full_rules=False):
    """Card lines for the code map: compact (about 12 lines); `qa-mem code <route>` has everything. `shown`: the
    locators runs confirmed, which are left out. Rules whose label is in `first` (untested, or in a file changed since
    the last visit) come before the others within the cap; `full_rules` (a brief's card) prints every rule and endpoint.
    The locators left out and the rules and endpoints left out each say so on a line of their own."""
    all_rows = codemap_rows(con, route)
    rows = [x for x in all_rows if x["kind"] != "route"]
    if not rows:
        return []
    by = {k: [x for x in rows if x["kind"] == k] for k in ("locator", "rule", "api")}
    # stable: alphabetical within each group; 'speed (2)' is the field 'speed' untested_rules names
    by["rule"].sort(key=lambda x: x["label"] not in first and re.sub(r"\s\(\d+\)$", "", x["label"]) not in first)
    uniq = {}
    for x in by["locator"]:  # confirmed by a run: shown above already; the same locator from two files: once
        if x["value"] not in shown and core.bare_locator(x["value"]) not in shown:
            uniq.setdefault(x["value"], x)
    by["locator"] = list(uniq.values())
    limits = {"locator": 15, "rule": len(by["rule"]) if full_rules else 6, "api": len(by["api"]) if full_rules else 4}
    out = []
    out.append(f"FROM CODE (hints from source, not requirements; unverified; {_codemap_behind(con, all_rows)}):")
    if by["locator"]:
        out.append(
            "- locators to try: "
            + "; ".join(f"{core.short(x['label'], 40)}={x['value']}" for x in by["locator"][: limits["locator"]])
        )
    for k, title in (("rule", "rules in code"), ("api", "endpoints called")):
        if by[k]:
            out.append(
                f"- {title}: "
                + "; ".join(f"{core.short(x['label'], 50)}: {core.short(x['value'], 80)}" for x in by[k][: limits[k]])
            )
    if more := max(0, len(by["locator"]) - limits["locator"]):
        out.append(f"- (+{more} more locators: qa-mem code '{route}')")
    if more := sum(max(0, len(by[k]) - limits[k]) for k in ("rule", "api")):
        out.append(f"- (+{more} more rules and endpoints: qa-mem code '{route}' --kind rule,api)")
    return out if len(out) > 1 else []


def codemap_repos(con):
    """[(repo, rows, exists)] for every source folder the code map knows (rows, or only bookkeeping: hashes, commit)."""
    counts = {r["repo"]: r["n"] for r in con.execute("SELECT repo, count(*) AS n FROM codemap GROUP BY repo")}
    for (key,) in con.execute("SELECT key FROM meta WHERE key LIKE 'codemap_%:%:%'"):
        repo = key.split(":", 2)[2]
        counts.setdefault(repo, 0)
    return [(repo, n, os.path.isdir(repo)) for repo, n in sorted(counts.items())]


def codemap_forget(con, repo):
    """Drop one source folder's rows and commits (a moved, re-cloned or retired repo). Returns rows removed, or None
    when the code map knows no such folder. A folder that is gone matches as typed (~, trailing /, relative)."""
    p = os.path.expanduser(repo)
    keys = {repo, os.path.realpath(p), os.path.normpath(os.path.abspath(p))}
    known = {r[0] for r in codemap_repos(con)} & keys
    if not known:
        return None
    n = 0
    with con:
        for key in known:
            n += con.execute("DELETE FROM codemap WHERE repo=?", (key,)).rowcount
            for a in CODEMAP_AREAS:
                con.execute(
                    "DELETE FROM meta WHERE key IN (?,?,?)",
                    (f"codemap_commit:{a}:{key}", f"codemap_hashes:{a}:{key}", f"codemap_waiting:{a}:{key}"),
                )
        drop_code_only_pages(con)
    return n


def code(con, q="", kinds=None):
    """`code`: every route known from source. `code <route|name>`: every code-map row for that page, or with `kinds`
    (`--kind rule,api`) only the rows of those kinds. `code --repos`: the source folders mapped (a folder that no
    longer exists is flagged)."""
    if q.strip() == "--repos" and codemap_repos(con):  # also folders with bookkeeping only (a map that never landed)
        return "MAPPED SOURCE FOLDERS:\n" + "\n".join(
            f"{repo}  {n} rows" + ("" if exists else "  (folder no longer exists: qa-mem codemap-forget '<it>')")
            for repo, n, exists in codemap_repos(con)
        )
    if not con.execute("SELECT 1 FROM codemap LIMIT 1").fetchone():
        return "no code map yet: run /qa-sdet:qa-init to map routes, locators, rules and endpoints from the source"
    if not q.strip():
        rows = con.execute(
            "SELECT page,label,file FROM codemap WHERE kind='route' AND area='frontend' AND page!='*' ORDER BY page"
        ).fetchall()
        n = dict(con.execute("SELECT kind, count(*) FROM codemap GROUP BY kind"))
        n_star = con.execute("SELECT count(*) FROM codemap WHERE page='*' AND kind='api'").fetchone()[0]
        return (
            "ROUTES FROM CODE:\n"
            + (
                "\n".join(f"{x['page']}  {x['label']}  ({x['file']})" for x in rows)
                or "(none: no frontend routes mapped yet)"
            )
            + f"\nTOTAL: {len(rows)} routes, {n.get('locator', 0)} locators, {n.get('rule', 0)} rules, "
            f"{n.get('api', 0)} endpoints ({n_star} backend: qa-mem code '*')"
        )
    if q.strip() == "*":
        route = "*"
    else:
        pg = find_page(con, q)
        route = pg["route"] if pg else core.norm_route(q)
    rows = [x for x in codemap_rows(con, route) if not kinds or x["kind"] in kinds]
    if not rows:
        return f"no code-map rows for '{q}'" + (f" of kind {','.join(sorted(kinds))}" if kinds else "")
    return f"CODE MAP {route} ({_codemap_behind(con, rows)}; hints from source, not requirements):\n" + "\n".join(
        f"[{x['kind']}] {x['label']} = {x['value']}  ({x['file']})" for x in rows
    )


def find_page(con, q):
    """Routes ('/x') match exactly; anything else matches a route or page name fuzzily."""
    q = q.strip()
    if not q:
        return None
    if q.startswith(("/", "#/", "#!/")) or "://" in q:
        return con.execute("SELECT * FROM pages WHERE route=?", (core.norm_route(q),)).fetchone()
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like, seg = f"%{esc}%", f"%/{esc}%"
    # Best first: the route itself (/zones, /zones.html), the exact page name, a route segment starting with
    # the word (/map.html before /roadmap), then the shortest route.
    return con.execute(
        "SELECT * FROM pages WHERE route LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\' OR route IN "
        "(SELECT page FROM codemap WHERE kind='route' AND label LIKE ? ESCAPE '\\') "
        "ORDER BY (route = ? OR route LIKE ? ESCAPE '\\') DESC, lower(coalesce(name, '')) = lower(?) DESC, "
        "route IN (SELECT page FROM codemap WHERE kind='route' AND lower(label)=lower(?)) DESC, "
        "route LIKE ? ESCAPE '\\' DESC, length(route) LIMIT 1",
        (like, like, like, "/" + q, f"/{esc}.%", q, q, seg),
    ).fetchone()
