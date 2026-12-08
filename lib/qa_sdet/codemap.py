"""The stored code map: apply, card block, `code`, forget."""

from __future__ import annotations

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


def _route_names(con, repo):
    """{route: [the names its route rows give]} of a repo's frontend, the shell menu's (`module <id> at <url>`) too."""
    out: dict = {}
    for page, value in con.execute(
        "SELECT page, coalesce(value, '') FROM codemap WHERE repo=? AND area='frontend' AND kind='route' AND page!='*'",
        (repo,),
    ):
        out.setdefault(page, set()).add(value)
    return {p: sorted(v) for p, v in sorted(out.items())}


def _name_key(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())


ROUTE_FILE_STEMS = {"index", "page", "+page", "route", "layout", "default"}  # a file named for its folder's route


def _file_key(rel):
    """'speedzoneform' from 'src/zones/SpeedZoneForm.tsx' or 'src/speed-zone-form/index.tsx'."""
    parts = rel.split("/")
    stem = parts[-1].split(".", 1)[0]
    return _name_key(parts[-2] if stem.lower() in ROUTE_FILE_STEMS and len(parts) > 1 else stem)


def _route_keys(route, names):
    """The file names a new route's page may be in: its last static segment ('zones' from '/admin/zones/:id') and the
    component its route rows name ('SpeedZoneForm', './pages/Zones.jsx')."""
    segs = [x for x in re.split(r"[/#!]+", route) if x and not x.startswith(":") and not re.search(r"[*\[\]{}]", x)]
    keys = {_name_key(segs[-1].split(".", 1)[0])} if segs else set()
    for name in names:
        words = re.findall(r"[A-Za-z_$][\w$-]*", re.sub(r"\.\w+$", "", name.strip()))
        if words:
            keys.add(_name_key(words[-1]))
    return keys - {""}


def check_routes(con, repo):
    """Once a repo's frontend map has landed whole (its waiting list empty): its route pages against the ones it had
    the last time (meta codemap_routes:<repo>; none yet, as in a DB from an older plugin: saved, nothing flagged). A
    route gone (removed, or renamed; a shell menu path too): the repo's frontend and every repo's tests lose their file
    hashes, so the next scan lists them all (their rows may sit on the route that went). A new route (not a shell menu
    path: its module page is the page): the repo's frontend files named like it (_route_keys) lose theirs, unless their
    rows are on it already. Either way codemap_remap:<repo> says why
    ({why, scan_again}) for init-status; a new route no file name matched is named there, for `--full`."""
    now, key = _route_names(con, repo), f"codemap_routes:{repo}"
    try:
        was = json.loads(core.meta(con, key) or "null")
    except ValueError:
        was = None
    core.set_meta(con, key, json.dumps(now))
    if not isinstance(was, dict):
        return
    gone = sorted(set(was) - set(now))
    new = sorted(r for r in set(now) - set(was) if not all(MODULE_RE.fullmatch(v) for v in now[r]))
    if gone:
        set_file_hashes(con, "frontend", repo, {})
        for (k,) in con.execute("SELECT key FROM meta WHERE key LIKE 'codemap_hashes:tests:%'").fetchall():
            core.set_meta(con, k, "{}")
        note = {
            "why": f"route {', '.join(gone[:5])} gone or renamed: this frontend and every tests area are listed again",
            "scan_again": True,
        }
    elif new:
        stored = file_hashes(con, "frontend", repo)
        relist, unmatched = set(), []
        for route in new:
            named = {rel for rel in stored if _file_key(rel) in _route_keys(route, now[route])}
            on_it = {
                src
                for (src,) in con.execute(
                    "SELECT DISTINCT src FROM codemap WHERE repo=? AND area='frontend' AND page=?", (repo, route)
                )
            }
            relist |= named - on_it
            if not named:
                unmatched.append(route)
        parts = [f"new route: {', '.join(sorted(relist)[:5])} listed again"] if relist else []
        if unmatched:
            parts.append(f"new route {', '.join(unmatched[:5])}: no file is named like it (`--full` maps its page)")
        if not parts:
            return
        set_file_hashes(con, "frontend", repo, {k: v for k, v in stored.items() if k not in relist})
        note = {"why": "; ".join(parts), "scan_again": bool(relist)}
    else:
        return
    core.set_meta(con, f"codemap_remap:{repo}", json.dumps(note))


def remap_notes(con, repos=None):
    """[{repo, why, scan_again}] of check_routes' notes (only `repos`' when given)."""
    out = []
    for k, v in con.execute("SELECT key, value FROM meta WHERE key LIKE 'codemap_remap:%' ORDER BY key"):
        repo = k[len("codemap_remap:") :]
        try:
            note = json.loads(v)
        except ValueError:
            continue
        if isinstance(note, dict) and (repos is None or repo in repos):
            out.append({"repo": repo, "why": str(note.get("why") or ""), "scan_again": bool(note.get("scan_again"))})
    return out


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


def dev_routes_loosened(con, cfg, record=True):
    """Whether the config's devRoutes lets routes through that the last scan dropped (a `keep` added, a segment taken
    out): their rows are gone and their files count as mapped, so only a full pass brings them back. Notes the rules for
    the next scan unless `record` is False (`--dry-run`). False when no scan noted any before."""
    rules, old = _dev_rules(cfg), core.meta(con, "codemap_devroutes") if con is not None else None
    if record and con is not None:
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


def _row_src(repo, file, files=()):
    """'src/x.tsx' from 'src/x.tsx:12', './src/x.tsx', '/abs/<repo>/src/x.tsx:12' (through a symlink of the repo too)
    or '<repo name>/src/x.tsx:12', as consumers.show prints a file with several repos: that one only when the repo's
    scanned `files` hold the stripped path and not the path as written."""
    rel = re.sub(r":\d[\d:-]*$", "", str(file or "").strip()[:500])  # capped, no backtracking
    root = repo.rstrip("/") + "/"
    if os.path.isabs(rel) and not rel.startswith(root):  # the scan keeps real paths: a symlinked folder resolved
        real = os.path.join(os.path.realpath(os.path.dirname(rel)), os.path.basename(rel))
        rel = real if real.startswith(root) else rel
    if os.path.isabs(rel) and rel.startswith(root):
        rel = rel[len(root) :]
    rel = rel[2:] if rel.startswith("./") else rel
    named = os.path.basename(repo.rstrip("/")) + "/"
    return rel[len(named) :] if rel.startswith(named) and rel not in files and rel[len(named) :] in files else rel


def _stored_file(file, src):
    """A row's file as stored: its source file relative to its repo (_row_src) with the line the mapper gave, so every
    reader of the `file` column (the consumer finder's _row_file among them) reads the file the scan listed."""
    line = re.search(r":\d[\d:-]*$", str(file or "").strip()[:500])
    return core.cap(src + (line.group() if line else ""))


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
        src = _row_src(repo, x.get("file"), read.get(repo, ())) if repo else ""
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
            else "page * locator or route (no card shows it)"
            if page_raw in ("*", "") and (area == "tests" or kind not in ("api", "rule"))
            else "mock or dev route (devRoutes)"
            if page_raw != "*" and dev_route(page_raw, cfg)
            else None
        )
        if why:
            dropped[why] = dropped.get(why, 0) + 1
        else:
            kept.append((x, repo, kind, label, src))
    return kept, dropped


def validate_codemap(cm, scan):
    """A code map checked against its scan, in memory (no DB): (the scan's repos by real path, the rows that can be
    stored, {why dropped: count}). Raises ValueError for a field of the wrong type, or rows whose repo or file the scan
    doesn't list (they would be lost for good: their files count as read)."""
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
        kept_ids = {id(k[0]) for k in kept}
        bad = sorted({str(x.get("file")) for x in rows if id(x) not in kept_ids})[:5]
        raise ValueError(
            f"{path_drops} of {len(rows)} rows have a repo or file that isn't in the scan file "
            f"(e.g. {bad}); every row's repo and file must be one listed there, relative to repos[].path. "
            "Only the mapper whose out= is this file fixes it; others ignore this"
        )
    return repos, kept, dropped


def apply_codemap(con, cm, scan, ts=None):
    """Upsert the rows of a code map (a qa-mapper's, or one built in memory like the shell menu's), using its scan for
    the repos, commits and which files were read. Rows from re-read or deleted files replace their old rows. A map
    whose rows don't fit the scan (wrong repo or file paths) is rejected (validate_codemap), so the mapper is told and
    nothing is lost. Returns {reason: count} of the rows dropped."""
    ts = ts or core.now()
    area = cm.get("area")
    repos, kept, dropped = validate_codemap(cm, scan)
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
                (page, kind, label, value, _stored_file(x.get("file"), src), repo, area, src, ts),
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
                if not con.execute(
                    "SELECT 1 FROM codemap WHERE page=? AND repo=? AND kind!='route' LIMIT 1 OFFSET ?",
                    (page, path, CODEMAP_PAGE_CAP),
                ).fetchone():
                    continue  # under the cap: no sort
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
            if area == "frontend" and not waiting:  # the whole map landed: did its routes move?
                check_routes(con, path)
        drop_code_only_pages(con)
    if not con.in_transaction:  # a bulk write: fresh planner statistics for the code-map indexes
        core.optimize(con)
    return dropped


GIT_WORKERS = 6


def _commits_behind(pair):
    repo, commit = pair
    if core.GIT_SLOW:
        return ""
    # a card is read on every page: a slow or hung git (network share) costs 2 s once, then counts are left out
    return (
        core.git(repo, "rev-list", "--count", "--end-of-options", f"{commit}..HEAD", "--", ".", timeout=2) or ""
    ).strip()


def _codemap_behind(con, rows):
    """'<sha>' or '<sha>, 12 commits behind' for the repos these rows came from (a card's backend rows included);
    one note per repo when several. Only commits that touch the mapped folder count."""
    commits = []  # [(repo, commit)] read from SQLite on the main thread
    pairs = []  # unique (repo, commit): areas of one repo mapped at one commit share a single git call
    seen = set()
    for repo, area in sorted({(x["repo"], x["area"]) for x in rows}):
        commit = core.meta(con, f"codemap_commit:{area}:{repo}")
        if commit is None or not core.COMMIT_RE.fullmatch(commit):
            continue
        commits.append((repo, commit))
        if (repo, commit) not in seen:
            seen.add((repo, commit))
            pairs.append((repo, commit))
    if len(pairs) > 1 and not core.GIT_SLOW:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(GIT_WORKERS, len(pairs))) as pool:
            counted = dict(zip(pairs, pool.map(_commits_behind, pairs), strict=True))
    else:
        counted = {pair: _commits_behind(pair) for pair in pairs}
    notes = {}
    for repo, commit in commits:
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
    share. ('', '') when there is no path. The method is '' (any) when the text doesn't show it. A GraphQL or RPC call
    keeps its operation: 'POST /graphql#SaveNote' is ('POST', 'graphql#savenote'). Any value is read as its text (a
    code-map value may be JSON); each text is parsed once a process (_api_ref)."""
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
    op = OPERATION_RE.match(t, m.end(1))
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
    path = "/".join(segs).lower()
    return method, path + (f"#{op.group(1).lower()}" if op and is_multiplex_endpoint(path) else "")


# a GraphQL or RPC operation named after the path (`POST /graphql#SaveNote`: references/code-map.md); `#/zones` and
# `#!/zones` are SPA routes, and an anchor on any other path never reaches the server
OPERATION_RE = re.compile(r"#([A-Za-z_][A-Za-z0-9_]{0,59})(?![A-Za-z0-9_])")
MULTIPLEX_RE = re.compile(r"(?:.+/)?(?:graphql|gql|rpc)")


def is_multiplex_endpoint(path):
    """An endpoint every operation of a GraphQL or RPC API goes through, named without its operation ('graphql',
    'api/gql'; not 'graphql#savenote'): a bug on it says nothing about which pages share it."""
    return "#" not in path and bool(MULTIPLEX_RE.fullmatch(path))


API_BASE_SEG_RE = re.compile(r"api|rest|v\d+(\.\d+)?|[\w-]+-api|api-[\w-]+")


def endpoint_tail(path):
    """The path without the base segments in front (api/v1/zones -> zones; never before :id): _same_endpoint(a, b)
    implies equal tails, so the endpoints sharing a tail are the only candidates (not all of them match)."""
    segs = path.split("/")
    i = 0
    while i < len(segs) - 1 and segs[i + 1] != ":id" and API_BASE_SEG_RE.fullmatch(segs[i]):
        i += 1
    return "/".join(segs[i:])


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
    """A copy of _module_bindings: the caller may change it."""
    return dict(_module_bindings(con))


def _module_bindings(con):
    return core.cached(con, "module_bindings", lambda: _read_bindings(con))


def _read_bindings(con):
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


def module_target(con, route, bindings=None):
    """The module page mounted at this shell route, or None."""
    bound = _module_bindings(con) if bindings is None else bindings
    return (bound.get(route) or (None, None))[1]


def shell_alias(con, module_route, bindings=None):
    """The shell routes that mount this module page (users open these, never the module path)."""
    bound = _module_bindings(con) if bindings is None else bindings
    return sorted(s for s, (_, m) in bound.items() if m == module_route)


def pattern_page(con, route):
    """The code-map route pattern a route with no rows of its own is an instance of, or None: the most specific one it
    matches segment by segment (a `:param` takes any one segment), as long as the route or one parameter longer (a
    tab left out: /x/y/:id is /x/y/:id/:tab). Found live: rows kept under /x/y/:id/:id, and runs on
    /x/y/:id/history that found none."""
    parts = route.strip("/").split("/")
    best = None
    for page in core.cached(con, "pattern_pages", lambda: _pattern_pages(con)):
        if page == route:
            continue
        pat = page.strip("/").split("/")
        if len(pat) == len(parts) + 1 and pat[-1].startswith(":"):
            pat_, extra = pat[:-1], 1
        elif len(pat) == len(parts):
            pat_, extra = pat, 0
        else:
            continue
        if all(p == r or p.startswith(":") for p, r in zip(pat_, parts, strict=True)) and any(
            not p.startswith(":") for p in pat_
        ):
            rank = (extra, sum(p.startswith(":") for p in pat_), page)  # same length first, then the fewest params
            best = min(best, (rank, page)) if best else (rank, page)
    return best[1] if best else None


def _pattern_pages(con):
    return [r[0] for r in con.execute("SELECT DISTINCT page FROM codemap WHERE instr(page, ':')")]


def _pages_with_rows(con):
    return core.cached(con, "pages_with_rows", lambda: {r[0] for r in con.execute("SELECT DISTINCT page FROM codemap")})


def screen_of(con, route, bindings=None):
    """The route pattern whose code-map rows `route` takes (codemap_rows), or None: the screen a tab route is a tab of.
    Runs save what they learn under the route they opened, so the pattern's own page may hold more of that screen."""
    if route == "*":
        return None
    module = module_target(con, route, bindings)
    have = _pages_with_rows(con)
    if route in have or (module or route) in have:
        return None
    return pattern_page(con, route)


def codemap_rows(con, route, include_backend=True):
    """This page's rows (a shell route's include its module page's) plus, with `include_backend`, the backend rows
    ('*') for the endpoints its frontend calls (same path; same method when both sides name one). A route with no rows
    of its own takes those of the route pattern it is an instance of (pattern_page)."""
    return list(core.cached(con, ("codemap_rows", route, include_backend), lambda: _rows(con, route, include_backend)))


def _rows(con, route, include_backend):
    module = module_target(con, route) if route != "*" else None
    rows = con.execute(
        "SELECT page,kind,label,value,file,repo,area,src FROM codemap WHERE page IN (?,?) ORDER BY kind, label",
        (route, module or route),
    ).fetchall()
    if not rows and route != "*" and (pattern := pattern_page(con, route)):
        return codemap_rows(con, pattern, include_backend)
    called = _called(rows) if include_backend and route != "*" else set()
    if called:
        by_tail, matched = core.cached(con, "backend_by_tail", lambda: _backend_by_tail(con)), {}
        for c in called:
            for i, ref, x in by_tail.get(endpoint_tail(c[1]), ()):
                if i not in matched and same_call(ref, c):
                    matched[i] = x
        rows += [matched[i] for i in sorted(matched)]  # in the backend's (kind, label) order
    return rows


def _backend_by_tail(con):
    """{endpoint tail: [(place in (kind, label) order, (METHOD or '', path), row)]} of the backend's api and rule rows."""
    out = {}
    for i, x in enumerate(
        con.execute(
            "SELECT page,kind,label,value,file,repo,area,src FROM codemap WHERE page='*' AND kind IN ('api','rule') "
            "ORDER BY kind, label"
        )
    ):
        ref = api_ref(x["label"])
        ref = ref if ref[1] else api_ref(x["value"])
        if ref[1]:
            out.setdefault(endpoint_tail(ref[1]), []).append((i, ref, x))
    return out


APP_WIDE_CALLERS = 5


def page_group(con, route, bindings=None):
    """The routes that are one page: a shell route with its module page, a module page with its shell routes."""
    bound = _module_bindings(con) if bindings is None else bindings
    group = {route} | {s for s, (_, m) in bound.items() if m == route}
    return group | ({bound[route][1]} if route in bound else set())


def code_group(con, route, bindings=None):
    """page_group, and for a route with no code-map rows of its own (a tab: screen_of) its screen's too: the routes
    whose rows are this page's code (codemap_rows), for what the card derives from its calls and component files."""
    group = page_group(con, route, bindings)
    screen = screen_of(con, route, bindings) if route != "*" else None
    return group | page_group(con, screen, bindings) if screen else group


def _with_aliases(pages, bound):
    """`pages` plus the shell routes of every module page among them: a bug or a run names whichever the user opened."""
    return sorted(set(pages) | {s for s, (_, m) in bound.items() if m in pages})


def _calls_by_page(con):
    """{page: {(METHOD or '', path)}} for every frontend page's `api` rows (shared: never change it)."""
    return core.cached(con, "calls_by_page", lambda: _read_calls(con))


def _calls_by_tail(con):
    """{endpoint tail: [(page, (METHOD or '', path))]} of every frontend page's calls."""

    def index():
        out = {}
        for page, refs in _calls_by_page(con).items():
            for ref in refs:
                out.setdefault(endpoint_tail(ref[1]), []).append((page, ref))
        return out

    return core.cached(con, "calls_by_tail", index)


def _read_calls(con):
    rows = {}
    for x in con.execute("SELECT page,kind,label,value FROM codemap WHERE kind='api' AND page!='*'"):
        rows.setdefault(x["page"], []).append(x)
    return {page: _called(r) for page, r in rows.items()}


def group_calls(con, group):
    """{(METHOD or '', path)} the pages of `group` call."""
    if "*" not in group:
        calls = _calls_by_page(con)
        return set().union(*(calls.get(p, ()) for p in group))
    return _called(
        con.execute(
            f"SELECT kind,label,value FROM codemap WHERE kind='api' AND page IN ({','.join('?' * len(group))})",
            sorted(group),
        )
    )


def sharing_pages(con, route):
    """Other pages whose frontend calls an endpoint this page calls: a bug in that endpoint may show on both."""
    bound = _module_bindings(con)
    group = code_group(con, route, bound)
    calls = _calls_by_page(con)
    mine = set().union(*(calls.get(p, ()) for p in group)) if route != "*" else set()
    if not mine:
        return []
    by_tail, out = _calls_by_tail(con), set()
    for ref in mine:
        pages = {p for p, c in by_tail.get(endpoint_tail(ref[1]), ()) if p not in group and same_call(ref, c)}
        # shortcut: an endpoint more than APP_WIDE_CALLERS other pages call (session, config) links nothing, or every
        # card would list every bug; upgrade to per-endpoint bug links if real shared bugs get missed
        if len(pages) <= APP_WIDE_CALLERS:
            out |= pages
    return _with_aliases(out, bound)


def app_wide_calls(con, route):
    """["GET api/lookups (7 other pages)", …]: the endpoints this page calls that more than APP_WIDE_CALLERS other
    pages call too, which sharing_pages leaves out (what prep tells a plan it left out)."""
    bound = _module_bindings(con)
    group = code_group(con, route, bound)
    calls = _calls_by_page(con)
    mine = set().union(*(calls.get(p, ()) for p in group)) if route != "*" else set()
    by_tail, out = _calls_by_tail(con), []
    for ref in sorted(mine):
        pages = {p for p, c in by_tail.get(endpoint_tail(ref[1]), ()) if p not in group and same_call(ref, c)}
        if len(pages) > APP_WIDE_CALLERS:
            out.append(f"{(ref[0] + ' ') if ref[0] else ''}{ref[1]} ({len(pages)} other pages)")
    return out


def _app_wide(con, ref, group):
    """More than APP_WIDE_CALLERS pages outside `group` call `ref`."""
    callers = {p for p, c in _calls_by_tail(con).get(endpoint_tail(ref[1]), ()) if p not in group and same_call(ref, c)}
    return len(callers) > APP_WIDE_CALLERS


def call_matcher(con, group):
    """A test of whether the pages of `group` (a code_group) call an endpoint ref (METHOD or '', path), or None when
    they call nothing. An endpoint every call of a GraphQL or RPC API goes through (`POST graphql`, no operation) is
    called by them only when at most APP_WIDE_CALLERS other pages call it: a bug on it says nothing of which page."""
    by_tail: dict[str, list] = {}
    for c in group_calls(con, group):
        by_tail.setdefault(endpoint_tail(c[1]), []).append(c)
    if not by_tail:
        return None
    return lambda ref: (
        any(same_call(ref, c) for c in by_tail.get(endpoint_tail(ref[1]), ()))
        and not (is_multiplex_endpoint(ref[1]) and _app_wide(con, ref, group))
    )


WRITE_METHODS = ("POST", "PUT", "PATCH", "DELETE")  # an unexercised write is listed before the reads


@core.record
class Caps:
    """How many code-map rows of each kind a card's FROM CODE prints; its `+N more` lines count the rest."""

    locators: int = 15  # locators to try (a ticket brief's: 25)
    rules: int | None = 6  # rules in code; None: every one (an explore brief's card)
    apis: int | None = 4  # endpoints called; None: every one


# words of a charter or a case that name no control, rule or endpoint: they would rank every row alike
FOCUS_STOP = frozenset(
    "the and for with from that this page user click open verify check should show shows field value button case "
    "test".split()
)
# a page's own controls: among locators a focus ranks alike, they come before a dialog's fields
TOP_LEVEL = frozenset("page create add new search filter tab toolbar table grid menu action save submit edit".split())
CODE_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|\d+")  # TaskDialog-nameInput: Task Dialog …
QUOTED_RE = re.compile(r"""(['"`])(.*?)\1""")


@functools.lru_cache(maxsize=4096)  # a card ranks the same labels again for each focus
def _words(text):
    """The lowercase words of `text`, camelCase, kebab-case and snake_case split ('TaskDialog-nameInput': task, dialog,
    name, input), its plain words (core.norm) too."""
    return frozenset(x.lower() for x in CODE_WORD_RE.findall(text)) | frozenset(core.norm(text).split())


def _code_tokens(*texts):
    """The stems (a trailing 's' off) of the words of `texts`: what a focus word is matched against."""
    return {x.rstrip("s") for t in texts for x in _words(str(t or ""))} - {""}


def _focus_stems(words):
    """The stems of a focus's words that can name a row: no filler (FOCUS_STOP), no word under 3 letters but numbers."""
    return {
        x.rstrip("s")
        for w in words
        for x in _words(str(w or ""))
        if (len(x) >= 3 or x.isdigit()) and x not in FOCUS_STOP and x.rstrip("s") not in FOCUS_STOP
    }


def _locator_text(value):
    """What a locator names: its quoted strings ('ActionDialog-dropdown' of getByTestId('ActionDialog-dropdown'), the
    role and name of getByRole), never its method names (a focus on a 'role' would rank every getByRole first)."""
    quoted = [x for _, x in QUOTED_RE.findall(str(value or ""))]
    return " ".join(quoted) if quoted else str(value or "")


def _rank(by, stems, later):
    """Sort the locators, rules and endpoints of `by` with the most focus words first: a locator of the page's own
    controls (TOP_LEVEL) before a dialog's field, a rule `later` is false for before the others, then alphabetical."""
    hits = lambda *texts: -len(stems & _code_tokens(*texts))
    by["locator"].sort(
        key=lambda x: (
            hits(x["label"], _locator_text(x["value"])),
            not (_code_tokens(x["label"], _locator_text(x["value"])) & TOP_LEVEL),
            x["label"].lower(),
        )
    )
    by["rule"].sort(key=lambda x: (hits(x["label"], x["value"]), later(x), x["label"].lower()))
    by["api"].sort(key=lambda x: (hits(x["label"], x["value"]), x["label"].lower()))


def codemap_block(con, route, confirmed, first=(), focus_words=(), caps: Caps | None = None):
    """Card lines for the code map: compact (about 12 lines); `qa-mem code <route>` has everything. `confirmed`:
    whether a locator value is one runs confirmed (in any spelling), which are left out. Rules whose label is in `first` (untested, or in a file changed since
    the last visit) come before the others within the cap. With `focus_words` (a charter, a ticket's cases) the
    locators, rules and endpoints they name come first; without, the order is alphabetical. `caps`: how many of each
    are printed (Caps). The locators left out and the rules and endpoints left out each say so on a line of their
    own."""
    caps = caps or Caps()
    all_rows = codemap_rows(con, route)
    rows = [x for x in all_rows if x["kind"] != "route"]
    if not rows:
        return []
    by = {k: [x for x in rows if x["kind"] == k] for k in ("locator", "rule", "api")}
    # stable: alphabetical within each group; 'speed (2)' is the field 'speed' untested_rules names
    later = lambda x: x["label"] not in first and re.sub(r"\s\(\d+\)$", "", x["label"]) not in first
    by["rule"].sort(key=later)
    uniq = {}
    for x in by["locator"]:  # confirmed by a run: shown above already; the same locator from two files: once
        if not confirmed(x["value"]):
            uniq.setdefault(x["value"], x)
    by["locator"] = list(uniq.values())
    if stems := _focus_stems(focus_words):
        _rank(by, stems, later)
    limits = {
        "locator": caps.locators,
        "rule": len(by["rule"]) if caps.rules is None else caps.rules,
        "api": len(by["api"]) if caps.apis is None else caps.apis,
    }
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


def _delete_repo_traces(con, repo):
    """Delete trace_knowledge rows (and their trace_hints) referencing `repo` inside the caller's transaction. Safe on
    pre-upgrade DBs that do not have trace_knowledge yet."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trace_knowledge'").fetchone():
        return 0
    p = os.path.expanduser(str(repo))
    keys = {str(repo), os.path.realpath(p), os.path.normpath(os.path.abspath(p))}
    drop = []
    for row in con.execute("SELECT id, repos, files FROM trace_knowledge").fetchall():
        try:
            repos_obj = json.loads(row["repos"] or "{}")
        except ValueError:
            repos_obj = {}
        try:
            files_obj = json.loads(row["files"] or "[]")
        except ValueError:
            files_obj = []
        refs = set(repos_obj) if isinstance(repos_obj, dict) else set()
        if isinstance(files_obj, list):
            refs |= {str(x.get("repo") or "") for x in files_obj if isinstance(x, dict)}
        if refs & keys:
            drop.append(row["id"])
    for tid in drop:
        con.execute("DELETE FROM trace_hints WHERE trace_id=?", (tid,))
        con.execute("DELETE FROM trace_knowledge WHERE id=?", (tid,))
    return len(drop)


def forget_repo_traces(con, repo):
    """Remove persisted trace knowledge and hints referencing `repo` (cycle-free helper shared with trace_memory)."""
    if con.in_transaction:
        return _delete_repo_traces(con, repo)
    with con:
        return _delete_repo_traces(con, repo)


def codemap_forget(con, repo):
    """Drop one source folder's rows, commits and persisted traces (a moved, re-cloned or retired repo). Returns rows
    removed, or None when the code map knows no such folder. A folder that is gone matches as typed (~, trailing /,
    relative)."""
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
            con.execute("DELETE FROM meta WHERE key IN (?,?)", (f"codemap_routes:{key}", f"codemap_remap:{key}"))
            _delete_repo_traces(con, key)
        drop_code_only_pages(con)
    core.reclaim_space(con)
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
            "SELECT page,label,value,file FROM codemap WHERE kind='route' AND area='frontend' AND page!='*' ORDER BY page"
        ).fetchall()
        router_pages = {core.norm_route(x["page"]) for x in rows if not MODULE_RE.fullmatch(str(x["value"] or ""))}

        def _route_line(x):
            m = MODULE_RE.fullmatch(str(x["value"] or ""))
            if m:
                target = core.norm_route(m.group(2))
                note = "; no router entry" if router_pages and target not in router_pages else ""
                tag = f"[shell -> {target}{note}]"
            else:
                tag = "[router]"
            return f"{x['page']}  {x['label']}  {tag}  ({x['file']})"

        n = dict(con.execute("SELECT kind, count(*) FROM codemap GROUP BY kind"))
        n_star = con.execute("SELECT count(*) FROM codemap WHERE page='*' AND kind='api'").fetchone()[0]
        return (
            "ROUTES FROM CODE:\n"
            + ("\n".join(_route_line(x) for x in rows) or "(none: no frontend routes mapped yet)")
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
