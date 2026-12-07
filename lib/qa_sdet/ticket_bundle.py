"""The ticket bundle: what `qa-mem prep` and `qa-mem trace-context` print for a plan or a trace to start from. The steps
both take are here, once (`gather`, a `Shared`): the project and its config, the AC field check, the tickets from Jira
read at the same time as the source folders (`explicit_repos`, `discover_repos`), the rules, memory's ticket context
for one lookup text (the query first, then the tickets' text), and the scrub (`seal`). Each command keeps its own
blocks (inbox.prep, trace.trace_context). Every block either prints, and its cap, is one row of `BLOCKS`; the caps only
the bundle uses are set here. `measure` writes prep's `bundle_size` event to the plugin log: each block's bytes and the
total, names and numbers only."""

from __future__ import annotations

import json
import os
import re
import sqlite3

from . import (
    bug_memory,
    codemap,
    core,
    gaps,
    jira,
    memory,
    plugin_log,
    scrub,
    source_files,
    ticket_change,
    trace_memory,
    workspace,
)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from pathlib import Path
    from typing import Any

    from .contracts import JsonObj

EVENT = "bundle_size"  # prep's plugin-log event: {"blocks": {name: bytes}, "total": bytes}
DB_ERRORS = (sqlite3.Error, OSError, ValueError)  # a memory DB read that fails: a lenient gather's warning
# the caps only the bundle uses (memory's, jira's, workspace's, gaps', trace memory's and bug memory's are theirs)
MAX_TERMS = 12  # words of the query and the tickets the lookup uses
MAX_CODEMAP_HITS = 40  # code-map rows a bundle lists: a big repo's bundle stays readable
MAX_ROUTES = 4  # candidate pages a bundle gives with their card, blind spots, sharing pages and code rows
ROUTE_ROWS = 60  # code-map rows per candidate page
CODE_ROUTES, CODE_ROWS = 3, 40  # prep's code-map rules and endpoints: of the top candidate routes, each at most
BACKEND_ROWS = 15  # of a route's CODE_ROWS, the slots kept for the linked server rules and endpoints (page '*')
RISK_ROUTES = 5  # the top candidate routes prep gives route_risk for
REPO_WORKERS = 6  # bounded git probes across source folders


@core.record
class Ask:
    """What one prep or trace-context call asks the bundle for."""

    project: str | Path  # the project folder, as given
    ticket_args: Sequence[str]  # the ticket numbers or keys, as given (config jiraKeyPrefix completes a number)
    query: str  # the user's own words; '' for none
    repos: Sequence[str]  # the --repo folders, as given


@core.record
class Shared:
    """The steps prep and trace-context share, taken once."""

    project: Path  # the project folder, its real path
    cfg: JsonObj  # the config
    keys: list[str]  # the tickets' keys
    ac_field: str  # config jiraAcField when it is a custom field id (customfield_<n>), else ''
    acli: str | None  # acli's path; None with no ticket or no acli
    tickets: list[JsonObj]  # each ticket's view and comments (jira.tickets); [] when acli is signed out
    signed_out: str  # acli's sign-in problem, from its first failed call; '' for none
    repos: list[JsonObj]  # the source folders with their git state (discover_repos)
    repo_warnings: list[str]  # a configured or mapped source folder that is gone
    rules: str  # the project's qa-rules.md, as a brief takes it
    lookup: str  # what memory looks up: the query first, then the tickets' text
    context: JsonObj  # memory.ticket_context of `lookup`; {} with no text or no DB
    meanwhile: Any  # what the caller's own read returned (run on this thread while Jira and the folders are read)
    db_warnings: list[str]  # a lenient gather's memory DB reads that failed


@core.record
class Block:
    """One block of the ticket bundle: who prints it and what caps it."""

    commands: tuple[str, ...]  # the commands that print it: prep, trace-context
    cap: str  # what caps it, in words; 'none' and what it holds when nothing does


BOTH, PREP, TRACE = ("prep", "trace-context"), ("prep",), ("trace-context",)
_CONTEXT = (
    f"{memory.CANDIDATES} candidate routes, {memory.FACTS} facts and {memory.PINNED} pinned app-wide ones, "
    f"{memory.BUGS} bugs, {memory.DECISIONS} decisions, {memory.OPEN_QUESTIONS} open questions, {memory.PATTERNS} "
    f"patterns, {memory.TERMS} terms"
)
_SOURCE = f"{MAX_TERMS} terms, {MAX_CODEMAP_HITS} code-map hits, {trace_memory.PRIOR_LIMIT} prior traces"
# the parts of prep's two largest blocks on real tickets (source and context, about 81% of a bundle: brain #88) whose
# bytes bundle_size records too, so a cut is chosen by measurement; the digest's keep-list (ADR 0008)
PARTS = {
    "source": (
        "repos", "warnings", "terms", "codemap_hits", "sharing_pages", "shared_endpoints_omitted", "prior_traces",
        "suggested_locations", "suggested_locations_omitted", "sibling_commits",
    ),
    "context": (
        "terms", "patterns", "decisions", "candidate_routes", "relevant_facts", "relevant_bugs", "open_questions",
        "code", "codemap_behind", "deployed_build", "last_tenant", "route_risk",
    ),
}  # fmt: skip
# Every block prep or trace-context prints, and its cap: tests/test_ticket_bundle.py fails a block with no row here.
# No block is cut by its size yet: prep's bundle_size events measure them first.
BLOCKS: dict[str, Block] = {
    "project": Block(TRACE, "none: one path"),
    "query": Block(TRACE, "none: the user's own words"),
    "keys": Block(BOTH, "none: the keys asked for"),
    "acli": Block(BOTH, "none: true, false or null"),
    "acli_error": Block(BOTH, "acli's first error, at most 200 characters"),
    "config": Block(PREP, "none: the config keys prep names that are set"),
    "config_missing": Block(PREP, "none: the names of the config keys a run needs and lacks"),
    "tickets": Block(
        BOTH,
        f"a ticket's newest {jira.COMMENTS} comments, each at most {jira.COMMENT_CHARS:,} characters; a linked "
        "issue's summary at most 200 characters; none on the description and the AC field",
    ),
    "plan_state": Block(PREP, "none: plan-find's newest run and reusable plan of the tickets"),
    "plan_skeleton": Block(PREP, "none: one entry per ticket"),
    "rules": Block(BOTH, f"{workspace.RULES_CAP:,} characters of qa-rules.md"),
    "context": Block(
        PREP,
        f"{_CONTEXT}; code: {CODE_ROWS} rows of each of the top {CODE_ROUTES} routes; route_risk: the "
        f"top {RISK_ROUTES} routes, {gaps.RISK_ITEMS} items a key",
    ),
    "source": Block(
        PREP,
        f"{_SOURCE}, the sharing pages of {MAX_ROUTES} pages, {core.MAX_TRACE_LOCATIONS} suggested locations, "
        f"sibling commits: {ticket_change.SIBLING_REPOS} repos a ticket, {ticket_change.SIBLING_COMMITS} commits "
        "each; none on the source folders and their warnings",
    ),
    "routes": Block(PREP, "none: every mapped route (qa-mem code)"),
    "bugs_open": Block(PREP, f"the newest {bug_memory.LISTING} bugs of each of {', '.join(core.VISIBLE)}"),
    "bugs_fixed": Block(PREP, f"the newest {bug_memory.LISTING} FIXED bugs"),
    "repos": Block(TRACE, "none: one entry per source folder"),
    "warnings": Block(TRACE, "none: one line per problem"),
    "memory": Block(
        TRACE,
        f"{_SOURCE}, {MAX_ROUTES} routes, each with its card, blind spots, sharing pages and "
        f"{ROUTE_ROWS} code rows; memory's context: {_CONTEXT}",
    ),
}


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


def _db_read(fn: Callable[[], Any], lenient: bool, warnings: list[str]) -> tuple[bool, Any]:
    """(whether it read, what it read): a lenient read that fails says so in `warnings`; a strict one raises."""
    try:
        return True, fn()
    except DB_ERRORS as e:
        if not lenient:
            raise
        warnings.append(f"memory DB not readable ({type(e).__name__}: {core.short(str(e), 120)}): memory left out")
        return False, None


def gather(
    con: sqlite3.Connection | None,
    ask: Ask,
    *,
    meanwhile: Callable[[Path, list[str]], Any] | None = None,
    lenient: bool = False,
) -> Shared:
    """The shared steps, once. `con`: the memory DB (None: no memory yet); `meanwhile(project, keys)`: the caller's own
    read, run on this thread while Jira and the source folders are read on two others; `lenient`: a memory DB read
    that fails is a warning (trace-context's read-only DB), not an error. A mistyped --repo or ticket key fails before
    any Jira call."""
    proj = workspace.project_dir(ask.project)
    cfg = core.config()
    keys = workspace.expand_keys(list(ask.ticket_args), cfg.get("jiraKeyPrefix")) if ask.ticket_args else []
    extra = explicit_repos(ask.repos)
    ac_field = str(cfg.get("jiraAcField") or "").strip()
    ac_field = ac_field if re.fullmatch(r"customfield_\d+", ac_field) else ""
    db_warnings: list[str] = []
    mapped: list[tuple[str, int, bool]] = []
    if con is not None:
        ok, got = _db_read(lambda: codemap.codemap_repos(con), lenient, db_warnings)
        con, mapped = (con, got) if ok else (None, [])
    acli = jira.acli_path() if keys else None
    own = meanwhile or (lambda _project, _keys: None)
    if acli:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=2) as pool:
            tickets_fut = pool.submit(jira.tickets, acli, keys, ac_field)
            repos_fut = pool.submit(discover_repos, proj, cfg, mapped, extra)
            later = own(proj, keys)
            rules = workspace.read_rules(proj)
            tickets, signed_out = tickets_fut.result()
            repos, repo_warnings = repos_fut.result()
    else:
        tickets, signed_out = [], ""
        repos, repo_warnings = discover_repos(proj, cfg, mapped, extra)
        later = own(proj, keys)
        rules = workspace.read_rules(proj)
    # scrubbed before any word is cut from it: a word alone is out of the context the scrub reads a secret by
    lookup = scrub.redact("\n".join(x for x in (ask.query, jira.ticket_text(tickets, ac_field)) if x.strip()))
    context: JsonObj = {}
    if con is not None and lookup:
        db = con
        ok, got = _db_read(lambda: memory.ticket_context(db, lookup), lenient, db_warnings)
        context = got if ok else {}
    return Shared(
        project=proj,
        cfg=cfg,
        keys=keys,
        ac_field=ac_field,
        acli=acli,
        tickets=tickets,
        signed_out=signed_out,
        repos=repos,
        repo_warnings=repo_warnings,
        rules=rules,
        lookup=lookup,
        context=context,
        meanwhile=later,
        db_warnings=db_warnings,
    )


def seal(bundle: Mapping[str, Any]) -> JsonObj:
    """The bundle as it is printed: every block scrubbed of secrets."""
    return scrub.redact_json(dict(bundle))


def _bytes(value: object) -> int:
    """A value's bytes as the bundle prints it (JSON, indent 1, UTF-8)."""
    return len(json.dumps(value, indent=1, ensure_ascii=False).encode())


def measure(project: Path, sealed: Mapping[str, Any]) -> None:
    """prep's one `bundle_size` event in the project's plugin log (once qa-out exists): each block's bytes and the
    whole bundle's, and the bytes of each part of the blocks PARTS names, names and numbers only, never a word of the
    bundle. Best effort: never raises."""
    blocks = {name: _bytes(value) for name, value in sealed.items()}
    parts = {
        block: {k: _bytes(v) for k, v in value.items() if k in names}
        for block, names in PARTS.items()
        if isinstance(value := sealed.get(block), dict) and value
    }
    fields = {"blocks": blocks, "total": _bytes(dict(sealed))} | ({"parts": parts} if parts else {})
    plugin_log.append_event(project, EVENT, fields, create=False)
