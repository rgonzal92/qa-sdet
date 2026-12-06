"""/qa-sdet:qa-plan --trace's helpers: `trace-context`, the one read-only bundle a source trace starts from (the source
folders with their git state, the Jira tickets, memory and the code map across frontend, backend and tests,
qa-rules.md), and `trace-out`, a saved trace's path in qa-out/traces/ (only with --save)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime

from . import cards, codemap, core, gaps, memory, scrub, ticket_bundle, trace_memory, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping, Sequence
    from pathlib import Path
    from typing import Any

    from .contracts import JsonObj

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
    """The words a lookup uses (memory.terms): each name whole and in its parts, at most MAX_TERMS (ticket_bundle)."""
    return memory.terms(text, ticket_bundle.MAX_TERMS)


def named_routes(text: str) -> list[str]:
    """The routes and endpoint paths the text names ('/form.html', '#/zones', '/api/admin/stats'), normalized."""
    found = (m.rstrip(".,;:!?") for m in _ROUTE_RE.findall(str(text)))
    return list(dict.fromkeys(core.norm_route(m) for m in found if not _LOCAL_PATH.match(m)))


def named_files(text: str) -> list[str]:
    """The source files the text names, relative or bare ('src/shared/AgencyLabel.tsx', 'zones.js'); a path starting
    with '/' is a route (named_routes)."""
    return list(dict.fromkeys(f for f in _FILE_RE.findall(str(text)) if not _NOT_FILE.search(f)))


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
    con: sqlite3.Connection, terms: Sequence[str], routes: Sequence[str], limit: int = ticket_bundle.MAX_CODEMAP_HITS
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
    """The pages to bundle, at most MAX_ROUTES (ticket_bundle): those the text names, memory's candidates for it, the page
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
        if len(out) == ticket_bundle.MAX_ROUTES:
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
                : ticket_bundle.ROUTE_ROWS
            ],
        }
        for r in routes[: ticket_bundle.MAX_ROUTES]
    ]


def _memory(
    con: sqlite3.Connection,
    context: Mapping[str, Any],
    text: str,
    query: str,
    live_repos: Mapping[str, JsonObj] | None = None,
) -> JsonObj:
    """What memory and the code map hold for the text (`context`: memory's ticket context of it, the ticket bundle's):
    the memory part of the bundle."""
    terms = plan_terms(query, text)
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
    """The words a lookup uses: the user's own first, then the tickets', at most MAX_TERMS (ticket_bundle). Cut from
    scrubbed text: a word is no longer in the context the scrub reads a secret by (`Bearer <token>`)."""
    words = extract_terms(scrub.redact(query)) + extract_terms(scrub.redact(text))
    return list(dict.fromkeys(words))[: ticket_bundle.MAX_TERMS]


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
    sharing = {p: codemap.sharing_pages(con, p) for p in pages[: ticket_bundle.MAX_ROUTES]} if con is not None else {}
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
    repos, warnings = ticket_bundle.discover_repos(
        proj, cfg, codemap.codemap_repos(con) if con is not None else [], extra_repos
    )
    return source_bundle_from_repos(con, repos, warnings, text, query, extra_routes)


# ---------- Jira ----------
def _jira_said(
    keys: list[str], acli: str | None, signed_out: str, tickets: list[JsonObj]
) -> tuple[bool | None, str, list[str]]:
    """(acli usable, its sign-in problem, warnings) of the ticket bundle's Jira read; None when no ticket was asked
    for."""
    if not keys:
        return None, "", []
    if not acli:
        return False, "", ["acli not installed: ticket details were not fetched from Jira (paste the ticket text)"]
    if signed_out:
        why = "acli is not signed in: ticket details were not fetched (run `acli jira auth login`, or paste the text)"
        return False, signed_out, [why]
    return True, "", [f"{t['key']}: {t['error']}" for t in tickets if t.get("error")]


def _unreadable(e: Exception) -> str:
    return f"memory DB not readable ({type(e).__name__}: {core.short(str(e), 120)}): memory left out"


def trace_context(
    project: str | Path, *, ticket_args: Sequence[str] = (), query: str = "", repos: Sequence[str] = ()
) -> JsonObj:
    """`trace-context`: one scrubbed bundle for /qa-sdet:qa-plan --trace (ticket_bundle.gather's shared steps, then its
    own blocks). Writes nothing: the memory DB is opened read-only (none, or an unreadable one, is said in `memory` and
    `warnings`), no qa-out/, nothing in a source folder."""
    con: sqlite3.Connection | None = None
    db_warnings: list[str] = []
    try:
        try:
            con = core.connect_ro()
        except ticket_bundle.DB_ERRORS as e:
            db_warnings.append(_unreadable(e))
        db_exists = con is not None
        ask = ticket_bundle.Ask(project=project, ticket_args=ticket_args, query=query, repos=repos)
        got = ticket_bundle.gather(con, ask, lenient=True)
        db_warnings += got.db_warnings
        acli, acli_error, warnings = _jira_said(got.keys, got.acli, got.signed_out, got.tickets)
        mem = _empty_memory(plan_terms(query, got.lookup), db_exists)
        if con is not None and not got.db_warnings:
            try:
                live = {str(r["path"]): r for r in got.repos if isinstance(r, dict) and r.get("path")}
                mem = _memory(con, got.context, got.lookup, query, live_repos=live)
            except ticket_bundle.DB_ERRORS as e:
                db_warnings.append(_unreadable(e))
    finally:
        if con is not None:
            con.close()
    bundle = {
        "project": str(got.project),
        "query": query,
        "keys": got.keys,
        "acli": acli,
        "acli_error": acli_error,
        "tickets": got.tickets,
        "repos": got.repos,
        "warnings": warnings + db_warnings + got.repo_warnings,
        "memory": mem,
        "rules": got.rules,
    }
    return ticket_bundle.seal(bundle)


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
