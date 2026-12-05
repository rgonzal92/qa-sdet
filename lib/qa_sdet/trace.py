"""/qa-sdet:qa-plan --trace's helpers: `trace-context`, the one read-only bundle a source trace starts from (the source
folders with their git state, the Jira tickets, memory and the code map across frontend, backend and tests,
qa-rules.md), and `trace-out`, a saved trace's path in qa-out/traces/ (only with --save)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime

from . import cards, codemap, core, gaps, jira, memory, scrub, source_files, trace_memory, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Mapping, Sequence
    from pathlib import Path
    from typing import Any

    from .contracts import JsonObj

MAX_CODEMAP_HITS = 40  # code-map rows a bundle lists: a big repo's bundle stays readable
MAX_ROUTES = 4  # candidate pages a bundle gives with their card, blind spots, sharing pages and code rows
MAX_TERMS = 12  # words of the query and the tickets the lookup uses
ROUTE_ROWS = 60  # code-map rows per candidate page
REPO_WORKERS = 6  # bounded git probes across source folders
TRACES_DIR = "traces"  # qa-out/traces/: saved traces, no run folder (core.RUN_ROOTS_ONLY)
# a route or endpoint as the text names it: a path or an SPA hash route (memory.ticket_context's form, without URLs)
_ROUTE_RE = re.compile(r"(?<![\w.:/])#!?/[\w/.-]*|(?<![\w.:/])/[\w#!/.-]+")
_FILE_RE = re.compile(r"(?<![\w./-])(?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z][A-Za-z0-9]{0,5}(?![\w/])")
# a path a ticket gives that is a machine's, not the app's: a log, a home folder
_LOCAL_PATH = re.compile(r"^/(?:tmp|home|usr|var|etc|opt|private|users|mnt|proc|root|srv)(?:/|$)", re.I)
# a "file" that is a host, a version or an abbreviation: qa.example.com, 18.x, e.g
_NOT_FILE = re.compile(
    r"\.(?:com|org|net|io|gov|edu|co|uk|us|dev|local|internal|example)$|^\d[\d.]*\.\w+$|^[a-z]\.[a-z]$", re.I
)


# ---------- the words and routes a query names ----------
def extract_terms(text: str) -> list[str]:
    """The words a lookup uses (memory.terms): each name whole and in its parts, at most MAX_TERMS."""
    return memory.terms(text, MAX_TERMS)


def named_routes(text: str) -> list[str]:
    """The routes and endpoint paths the text names ('/form.html', '#/zones', '/api/admin/stats'), normalized."""
    found = (m.rstrip(".,;:!?") for m in _ROUTE_RE.findall(str(text)))
    return list(dict.fromkeys(core.norm_route(m) for m in found if not _LOCAL_PATH.match(m)))


def named_files(text: str) -> list[str]:
    """The source files the text names, relative or bare ('src/shared/AgencyLabel.tsx', 'zones.js'); a path starting
    with '/' is a route (named_routes)."""
    return list(dict.fromkeys(f for f in _FILE_RE.findall(str(text)) if not _NOT_FILE.search(f)))


# ---------- source folders ----------
def repo_info(path: str | Path, sources: Sequence[str], rows: int = 0) -> JsonObj:
    """One source folder, read only: its real path, whether it exists, where it was named (sources), its code-map
    rows, and its git root, branch, short HEAD and whether it has changes (None outside git)."""
    p = os.path.realpath(os.path.expanduser(str(path)))
    info: JsonObj = {"path": p, "exists": os.path.isdir(p), "sources": list(sources), "codemap_rows": rows}
    info |= dict.fromkeys(("git_root", "branch", "head", "dirty"))
    root = (core.git(p, "rev-parse", "--show-toplevel") or "").strip() if info["exists"] else ""
    if root:
        info["git_root"] = root
        info["branch"] = (core.git(p, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
        info["head"] = (core.git(p, "rev-parse", "--short", "HEAD") or "").strip() or None
        # no index refresh (nothing written), and only this folder: a --repo inside a bigger repo is dirty on its own
        status = core.git(p, "--no-optional-locks", "status", "--porcelain", "--", ".")
        info["dirty"] = None if status is None else bool(status.strip())
    return info


SIBLING_REPOS = 3  # the workspace siblings a ticket's commits bring in at most
SIBLING_WORKERS = 6  # the sibling repos asked at once
SIBLING_TIMEOUT = 3  # seconds one sibling's `git log` may take


def sibling_repos(roots: Iterable[str], key: str, known: Iterable[str] = ()) -> JsonObj:
    """The git repos directly under the `roots` folders (sourceRoots, --workspace) whose last commits on HEAD name `key`
    as a whole word: {"roots", "repos": the newest SIBLING_REPOS, each {repo, commits: [{commit, subject}]}, "more":
    how many others name it}. Read-only: one `git log -n 5` each, SIBLING_WORKERS at once, SIBLING_TIMEOUT seconds
    each; a repo already `known` (a --repo), one git hung on before (core.GIT_SLOW), or one never read as source
    (source_files.repo_forbidden) is not asked."""
    from concurrent.futures import ThreadPoolExecutor

    seen = {os.path.realpath(k) for k in known}
    forbidden = source_files.forbidden_roots()
    tops = [os.path.realpath(os.path.expanduser(r)) for r in roots]
    kids = sorted(
        {
            real
            for top in tops
            if os.path.isdir(top)
            for e in os.scandir(top)
            if e.is_dir()
            and os.path.exists(os.path.join(e.path, ".git"))
            and (real := os.path.realpath(e.path)) not in seen
            and real not in core.GIT_SLOW
            and not source_files.repo_forbidden(real, forbidden)
        }
    )
    word = re.compile(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", re.I)

    def look(repo: str) -> tuple[int, str, list[JsonObj]]:
        out = core.git(
            repo, "log", "-n", "5", "--no-show-signature", "--fixed-strings", "--regexp-ignore-case", f"--grep={key}",
            "--format=%x1e%H%x1f%ct%x1f%s%x1f%B", "HEAD", timeout=SIBLING_TIMEOUT,
        )  # fmt: skip
        commits, newest = [], 0
        for part in (out or "").split("\x1e")[1:]:
            sha, when, subject, body = (part.split("\x1f") + ["", "", ""])[:4]
            if word.search(body or subject):
                commits.append({"commit": sha[:12], "subject": subject})
                newest = max(newest, int(when) if when.isdigit() else 0)
        return newest, repo, commits

    with ThreadPoolExecutor(max_workers=SIBLING_WORKERS) as pool:
        hits = sorted((h for h in pool.map(look, kids) if h[2]), key=lambda h: (-h[0], h[1]))
    return {
        "roots": tops,
        "repos": [{"repo": repo, "commits": commits} for _, repo, commits in hits[:SIBLING_REPOS]],
        "more": max(len(hits) - SIBLING_REPOS, 0),
    }


def explicit_repos(repos: Iterable[str]) -> list[str]:
    """The --repo folders as real paths; BadInput for one that is no folder (a typo must not trace nothing), or one
    never read as source: /, home, qa-sdet's data or config, a credential folder (source_files.repo_forbidden)."""
    out, roots = [], source_files.forbidden_roots()
    for r in repos:
        real = os.path.realpath(os.path.expanduser(r))
        if not os.path.isdir(real):
            raise core.BadInput(f"--repo: not a folder: {r}")
        if source_files.repo_forbidden(real, roots):
            raise core.BadInput(f"--repo: never read as source (home, qa-sdet's data or config, credentials): {r}")
        out.append(real)
    return out


def discover_repos(
    project: Path, cfg: Mapping[str, Any], mapped: Sequence[tuple[str, int, bool]], extra: Sequence[str] = ()
) -> tuple[list[JsonObj], list[str]]:
    """(source folders, warnings): the --repo folders (`extra`, already real paths), config's sourcePaths, the code
    map's folders (`mapped`: codemap.codemap_repos) and the project, once each by real path, each with every place
    that named it. A configured or mapped folder that is gone is listed and warned about, never fatal."""
    named: dict[str, list[str]] = {}
    rows: dict[str, int] = {}
    for source, paths in (
        ("arg", list(extra)),
        ("config", core.strs(cfg, "sourcePaths")),
        ("codemap", [repo for repo, _, _ in mapped]),
        ("project", [str(project)]),
    ):
        for p in paths:
            places = named.setdefault(os.path.realpath(os.path.expanduser(p)), [])
            if source not in places:
                places.append(source)
    for repo, n, _ in mapped:
        real = os.path.realpath(os.path.expanduser(repo))
        rows[real] = rows.get(real, 0) + n
    items = list(named.items())
    if len(items) > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(REPO_WORKERS, len(items))) as pool:
            repos = list(pool.map(lambda it: repo_info(it[0], it[1], rows.get(it[0], 0)), items))
    else:
        repos = [repo_info(p, sources, rows.get(p, 0)) for p, sources in items]
    warnings = []
    for r in repos:
        if r["exists"]:
            continue
        if "codemap" in r["sources"]:
            warnings.append(f"the code map's source folder is gone: {r['path']} (qa-mem codemap-forget '<it>')")
        else:
            warnings.append(f"sourcePaths names a folder that is gone: {r['path']}")
    return repos, warnings


# ---------- memory and the code map ----------
def _empty_memory(terms: list[str], exists: bool) -> JsonObj:
    return {
        "db_exists": exists,
        "deployed_build": None,
        "terms": terms,
        "candidate_routes": [],
        "relevant_facts": [],
        "relevant_bugs": [],
        "decisions": [],
        "patterns": [],
        "codemap_hits": [],
        "routes": [],
        "prior_traces": [],
    }


def _row(x: Mapping[str, Any]) -> JsonObj:
    return {k: x[k] for k in ("repo", "area", "page", "kind", "label", "value", "file")}


def codemap_hits(
    con: sqlite3.Connection, terms: Sequence[str], routes: Sequence[str], limit: int = MAX_CODEMAP_HITS
) -> list[JsonObj]:
    """Code-map rows of every area (frontend, the backend's page '*', tests) the query names, best first: a route or
    endpoint path it names (+10), each of its words in the page, label or file (+3), each other word in the value
    (+1). A word matches by its stem ('zones' finds 'zone'). At most `limit`."""
    stems = list(dict.fromkeys(t[:-1] if len(t) > 3 and t.endswith("s") else t for t in terms))
    paths = [r.lower() for r in routes]
    scored = []
    for x in con.execute("SELECT repo, area, page, kind, label, value, file, src FROM codemap"):
        main = " ".join(str(x[k] or "") for k in ("page", "label", "file", "src")).lower()
        value = str(x["value"] or "").lower()
        hit = {s for s in stems if s in main}
        score = 3 * len(hit) + sum(1 for s in stems if s not in hit and s in value)
        if any(p == str(x["page"]).lower() or p in main or p in value for p in paths):
            score += 10
        if score:
            scored.append({**_row(x), "score": score})
    scored.sort(key=lambda h: (-h["score"], h["area"], h["page"], h["kind"], h["label"], str(h["file"] or "")))
    return scored[:limit]


def candidate_routes(
    con: sqlite3.Connection, named: Sequence[str], context: Mapping[str, Any], query: str, hits: Sequence[JsonObj]
) -> list[str]:
    """The pages to bundle, at most MAX_ROUTES: those the text names, memory's candidates for it, the page the query
    reads as, then the frontend pages of the code-map hits; each a page memory knows."""
    out: list[str] = []
    found = codemap.find_page(con, query) if query.strip() else None
    for r in [
        *named,
        *(c["route"] for c in context.get("candidate_routes") or []),
        *([found["route"]] if found else []),
        *(h["page"] for h in hits if h["area"] == "frontend" and h["page"] != "*"),
    ]:
        if r not in out and r != "*" and _known(con, r):
            out.append(r)
        if len(out) == MAX_ROUTES:
            break
    return out


def _known(con: sqlite3.Connection, route: str) -> bool:
    return con.execute("SELECT 1 FROM pages WHERE route=?", (route,)).fetchone() is not None


def route_bundle(con: sqlite3.Connection, routes: Sequence[str], focus: str) -> list[JsonObj]:
    """Per page: its card (what runs saw, the bugs, the code map in short), its blind spots, the pages sharing its
    endpoints and its code-map rows (with the backend rows of the endpoints it calls; at most ROUTE_ROWS)."""
    return [
        {
            "route": r,
            "card": cards.card(con, r, focus=focus or None),
            "blindspots": json.loads(gaps.blindspots(con, r, as_json=True)),
            "sharing_pages": codemap.sharing_pages(con, r),
            "code_rows": [{k: v for k, v in _row(x).items() if k != "page"} for x in codemap.codemap_rows(con, r)][
                :ROUTE_ROWS
            ],
        }
        for r in routes[:MAX_ROUTES]
    ]


def _memory(
    con: sqlite3.Connection,
    text: str,
    terms: list[str],
    query: str,
    live_repos: Mapping[str, JsonObj] | None = None,
) -> JsonObj:
    """What memory and the code map hold for the text (terms: its words): the memory part of the bundle."""
    context = memory.ticket_context(con, text + "\n" + " ".join(terms)) if text.strip() or terms else {}
    named = named_routes(text)
    hits = codemap_hits(con, terms, named)
    routes = candidate_routes(con, named, context, query, hits)
    prior = trace_memory.prior_traces(con, terms, [*named, *routes], live_repos=live_repos)
    return {
        **_empty_memory(terms, True),
        "deployed_build": core.meta(con, "build"),
        "candidate_routes": context.get("candidate_routes") or [],
        "relevant_facts": context.get("relevant_facts") or [],
        "relevant_bugs": context.get("relevant_bugs") or [],
        "decisions": context.get("decisions") or [],
        "patterns": context.get("patterns") or [],
        "codemap_hits": hits,
        "routes": route_bundle(con, routes, query or " ".join(terms)),
        "prior_traces": prior,
    }


def plan_terms(query: str, text: str) -> list[str]:
    """The words a lookup uses: the user's own first, then the tickets', at most MAX_TERMS."""
    return list(dict.fromkeys(extract_terms(query) + extract_terms(text)))[:MAX_TERMS]


def source_bundle_from_repos(
    con: sqlite3.Connection | None,
    repos: list[JsonObj],
    warnings: list[str],
    text: str,
    query: str = "",
    extra_routes: Sequence[str] = (),
) -> JsonObj:
    """Build `source_bundle`'s dict from already-discovered `(repos, warnings)` and main-thread DB reads."""
    terms = plan_terms(query, text)
    named = named_routes(text)
    hits = codemap_hits(con, terms, named) if con is not None else []
    extra = [core.norm_route(r) for r in extra_routes if str(r or "").strip() not in ("", "*")]
    pages = list(
        dict.fromkeys(
            r for r in (*named, *extra, *(h["page"] for h in hits if h["area"] == "frontend")) if r and r != "*"
        )
    )
    sharing = {p: codemap.sharing_pages(con, p) for p in pages[:MAX_ROUTES]} if con is not None else {}
    wide = {p: w for p in sharing if (w := codemap.app_wide_calls(con, p))} if con is not None else {}
    live = {str(r["path"]): r for r in repos if isinstance(r, dict) and r.get("path")}
    prior = trace_memory.prior_traces(con, terms, pages, live_repos=live) if con is not None else []
    files = [*named_files(text), *(str(h["file"] or "") for h in hits)]
    locs, more = trace_memory.suggested_locations(con, pages, files, live_repos=live) if con is not None else ([], 0)
    return {
        "repos": repos,
        "warnings": warnings,
        "terms": terms,
        "codemap_hits": hits,
        "sharing_pages": sharing,
        **({"shared_endpoints_omitted": wide} if wide else {}),  # too many callers to list as sharing pages
        "prior_traces": prior,
        "suggested_locations": locs,
        **({"suggested_locations_omitted": more} if more else {}),
    }


def source_bundle(
    con: sqlite3.Connection | None,
    proj: Path,
    cfg: Mapping[str, Any],
    text: str,
    query: str = "",
    extra_repos: Sequence[str] = (),
    extra_routes: Sequence[str] = (),
) -> JsonObj:
    """The source part of a plan's bundle (`qa-mem prep`): the source folders with their git state (discover_repos),
    their warnings, the lookup's words, the code-map rows the text names, and for each candidate page (named in text,
    from `extra_routes`, or frontend code-map hits) the pages sharing its endpoints. Reads only (con read-only or None:
    no memory yet)."""
    repos, warnings = discover_repos(proj, cfg, codemap.codemap_repos(con) if con is not None else [], extra_repos)
    return source_bundle_from_repos(con, repos, warnings, text, query, extra_routes)


# ---------- Jira and the project's rules ----------
def _tickets_from(
    acli: str | None, keys: list[str], ac_field: str
) -> tuple[bool | None, str, list[JsonObj], list[str]]:
    if not keys:
        return None, "", [], []
    if not acli:
        return False, "", [], ["acli not installed: ticket details were not fetched from Jira (paste the ticket text)"]
    tickets, signed_out = jira.tickets(acli, keys, ac_field)
    if signed_out:
        why = "acli is not signed in: ticket details were not fetched (run `acli jira auth login`, or paste the text)"
        return False, signed_out, [], [why]
    return True, "", tickets, [f"{t['key']}: {t['error']}" for t in tickets if t.get("error")]


def _tickets(keys: list[str], ac_field: str) -> tuple[bool | None, str, list[JsonObj], list[str]]:
    """(acli usable, its sign-in problem, the tickets, warnings) for the keys, through inbox's read-only acli calls;
    acli None when no ticket was asked for."""
    return _tickets_from(jira.acli_path() if keys else None, keys, ac_field)


def trace_context(
    project: str | Path, *, ticket_args: Sequence[str] = (), query: str = "", repos: Sequence[str] = ()
) -> JsonObj:
    """`trace-context`: one scrubbed bundle for /qa-sdet:qa-plan --trace. Writes nothing: the memory DB is opened read-only
    (none, or an unreadable one, is said in `memory` and `warnings`), no qa-out/, nothing in a source folder."""
    proj = workspace.project_dir(project)
    cfg = core.config()
    keys = workspace.expand_keys(ticket_args, cfg.get("jiraKeyPrefix")) if ticket_args else []
    extra = explicit_repos(repos)
    ac_field = str(cfg.get("jiraAcField") or "").strip()
    ac_field = ac_field if re.fullmatch(r"customfield_\d+", ac_field) else ""
    con: sqlite3.Connection | None = None
    mapped: list[tuple[str, int, bool]] = []
    db_warnings: list[str] = []
    db_exists = False
    try:
        con = core.connect_ro()
        if con is not None:
            db_exists = True
            mapped = codemap.codemap_repos(con)
    except (sqlite3.Error, OSError, ValueError) as e:
        if con is not None:
            con.close()
            con = None
        db_warnings.append(f"memory DB not readable ({type(e).__name__}: {core.short(str(e), 120)}): memory left out")
    try:
        acli_bin = jira.acli_path() if keys else None
        if acli_bin:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=2) as pool:
                t_fut = pool.submit(_tickets_from, acli_bin, keys, ac_field)
                r_fut = pool.submit(discover_repos, proj, cfg, mapped, extra)
                rules = workspace.read_rules(proj)
                acli, acli_error, tickets, warnings = t_fut.result()
                found, repo_warnings = r_fut.result()
        else:
            acli, acli_error, tickets, warnings = _tickets_from(acli_bin, keys, ac_field)
            found, repo_warnings = discover_repos(proj, cfg, mapped, extra)
            rules = workspace.read_rules(proj)
        text = "\n".join(x for x in (query, jira.ticket_text(tickets, ac_field)) if x.strip())
        terms = plan_terms(query, text)
        mem = _empty_memory(terms, db_exists)
        if con is not None:
            try:
                live = {str(r["path"]): r for r in found if isinstance(r, dict) and r.get("path")}
                mem = _memory(con, text, terms, query, live_repos=live)
            except (sqlite3.Error, OSError, ValueError) as e:
                db_warnings.append(
                    f"memory DB not readable ({type(e).__name__}: {core.short(str(e), 120)}): memory left out"
                )
    finally:
        if con is not None:
            con.close()
    bundle = {
        "project": str(proj),
        "query": query,
        "keys": keys,
        "acli": acli,
        "acli_error": acli_error,
        "tickets": tickets,
        "repos": found,
        "warnings": warnings + db_warnings + repo_warnings,
        "memory": mem,
        "rules": rules,
    }
    return scrub.redact_json(bundle)


# ---------- --save ----------
def trace_out(
    project: str | Path,
    *,
    keys: Sequence[str] = (),
    title: str | None = None,
    label: str | None = None,
    day: str | None = None,
) -> Path:
    """`trace-out`: a fresh path <project>/qa-out/traces/<YYYY-MM-DD>-<stem>[-n].md for a saved trace, never one that
    exists (a dangling link counts). Makes qa-out/ (owner-only, git-excluded) and traces/ (owner-only); refuses a link
    or a file in either's place. The stem: the ticket's folder name (one key), the keys joined (several, the title's
    slug after them), or the label's slug."""
    proj = workspace.project_dir(project)
    if bool(keys) == bool(label) or (title and not keys):
        raise core.BadInput("trace-out: give --keys (with an optional --title) or --label")
    if len(keys) == 1:
        stem = workspace.ticket_folder_name(keys[0], title)
    elif keys:
        slug = workspace.ticket_slug(title)
        stem = workspace.run_label(keys=list(keys)) + (f"-{slug}" if slug else "")
    else:
        stem = workspace.ticket_slug(label, max_len=60) or "trace"
    out = core.ensure_qa_out(proj)
    core.git_exclude(proj)  # a qa-out made before git init, or by hand: excluded now too
    traces = out / TRACES_DIR
    try:
        os.mkdir(traces, 0o700)
    except FileExistsError:
        pass
    except OSError as e:
        raise core.BadInput(f"can't create {traces}: {e.strerror}") from e
    if os.path.islink(traces) or not os.path.isdir(traces):
        raise core.BadInput(f"not a folder: {traces} (move it away)")
    base = f"{day or datetime.now().strftime('%Y-%m-%d')}-{stem}"  # noqa: DTZ005 - the user's local date, as rundir
    for n in range(1, 1000):
        path = traces / (f"{base}.md" if n == 1 else f"{base}-{n}.md")
        if not os.path.lexists(path):
            return path
    raise core.BadInput(f"trace-out: {traces} already holds {base}.md to {base}-999.md")
