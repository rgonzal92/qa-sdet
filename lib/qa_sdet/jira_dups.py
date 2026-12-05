"""Context-aware Jira defect search, bounded candidate enrichment, and v2 `.data/jira-dups.json` cache.

Shared engine used by `dup-check`, `bug-context`, and `report` handoff rendering. Read-only against Jira (`acli`
`workitem search` with default fields -> selective `workitem view` enrichment + 1-hop `Duplicate` link following).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import bug_draft, bug_memory, core, jira, results, run_folder, scrub, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping, Sequence
    from typing import Any

    from .contracts import JsonObj

MAX_WORKERS = 6
OPEN_LIMIT = 20
RESOLVED_LIMIT = 15
FALLBACK_LIMIT = 15
ENRICH_CAP = 6
ENRICH_OPEN_SLOTS = 4
ENRICH_RESOLVED_SLOTS = 2
MAX_DUP_LINKS = 2
MAX_CANDIDATES = 15
DESCRIPTION_CAP = 1000
REASON_CAP = 300
MIN_OPEN_BEFORE_FALLBACK = 3

VIEW_FIELDS = "summary,description,status,resolution,issuetype,priority,labels,components,issuelinks,updated"
VIEW_FALLBACK_FIELDS = "summary,description,status,resolution,issuetype,priority,updated"

PROJECT_RE = re.compile(r"[A-Z][A-Z0-9_]*", re.ASCII)
BUG_ID_RE = re.compile(r"BUG-\d+", re.ASCII)
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
HEX_ID_RE = re.compile(r"\b[0-9a-f]{8,}\b", re.I)
CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
ERROR_CLASS_RE = re.compile(r"\b(?:[A-Z][a-zA-Z0-9]+(?:Error|Exception|Fault|Failure)|ERR_[A-Z0-9_]+)\b")
GRAPHQL_OP_RE = re.compile(r"/graphql#([A-Za-z][A-Za-z0-9_]{1,60})", re.I)
ROUTE_LINE_RE = re.compile(r"(?im)^\*{0,2}route:?\*{0,2}\s*`?([^\s`]+)`?")
ENDPOINT_RE = re.compile(
    r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD)\s+(/[^\s`'\"→>]+)(?:\s*(?:→|->|:)?\s*(\d{3}))?",
    re.I,
)
PATH_RE = re.compile(r"(?<![\w.:/])#!?/[\w/.-]*|(?<![\w.:/])/[\w#!/.-]+")
JQL_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
JQL_KEYWORDS = {"AND", "OR", "NOT"}

SHORT_TOKENS = {
    "id",
    "ui",
    "qa",
    "ip",
    "db",
    "sso",
    "csv",
    "pdf",
    "utc",
    "api",
    "nan",
    "xml",
    "sql",
    "jwt",
    "tls",
    "ssl",
    "url",
    "uri",
    "dom",
    "css",
    "svg",
    "png",
    "eof",
    "5xx",
    "4xx",
}
HTTP_CODES = {"400", "401", "403", "404", "409", "422", "500", "502", "503", "504"}
PATH_NOISE = {"api", "v1", "v2", "v3", "graphql", "rest", "app", "index", "html", "htm", "home", "www", "http", "https"}
STOP_WORDS = set(
    """the and for with without from into onto that this these those are was were been being have has had not
can could should would must will when then than but its their there here what which who how why all any each per via
also only just more most less such page pages field fields value values user users click button new fix fixed issue
ticket story bug bugs test tests after before while does did still on in at to of by as is be or an no if it up do so
actual expected behavior behaviour summary steps reproduce evidence notes additional findings""".split()
)
FILLER_VERBS = {
    "accept",
    "accepts",
    "accepted",
    "allow",
    "allows",
    "allowed",
    "fail",
    "fails",
    "failed",
    "failing",
    "broken",
    "breaks",
    "break",
    "wrong",
    "show",
    "shows",
    "shown",
    "showing",
    "missing",
    "unable",
    "cannot",
    "instead",
    "returns",
    "return",
    "returned",
    "displays",
    "display",
    "displayed",
    "appears",
    "appear",
    "works",
    "work",
    "working",
    "error",
    "errors",
    "saves",
    "save",
    "saved",
    "saving",
}
DEFECT_TYPES = {"bug", "defect", "incident", "sub-bug", "subbug", "problem", "fault"}
NON_DEFECT_TYPES = {"story", "epic", "initiative", "feature", "theme"}
ASSESSMENT_VERDICTS = ("confirmed_duplicate", "likely_duplicate", "regression", "related_distinct")
MATCH_REQUIRED_VERDICTS = {"confirmed_duplicate", "likely_duplicate", "regression"}


@core.record
class DefectSignals:
    """Structured search signals extracted from a draft, run entry, failed cases, or free-text query."""

    title: str = ""
    title_terms: tuple[str, ...] = ()
    area_terms: tuple[str, ...] = ()
    error_signatures: tuple[str, ...] = ()
    endpoint_tokens: tuple[str, ...] = ()
    symptom_terms: tuple[str, ...] = ()
    extra_terms: tuple[str, ...] = ()


@core.record
class SearchQuery:
    """One read-only Jira search query planned for Phase 1 discovery."""

    purpose: str
    jql: str
    limit: int
    resolved: bool = False


@core.record
class SearchOptions:
    """Execution parameters for duplicate discovery and enrichment."""

    projects: tuple[str, ...] = ()
    exclude_keys: tuple[str, ...] = ()
    extra_searches: tuple[str, ...] = ()
    enrich: bool = True
    acli: str = ""
    extra_only: bool = False


@core.record
class DupCandidate:
    """One candidate Jira ticket surfaced by duplicate discovery."""

    key: str
    summary: str = ""
    status: str = ""
    status_category: str = ""
    resolution: str = ""
    lifecycle: str = "open"
    issuetype: str = ""
    priority: str = ""
    labels: tuple[str, ...] = ()
    components: tuple[str, ...] = ()
    updated: str = ""
    description: str = ""
    issuelinks: tuple[JsonObj, ...] = ()
    matched_queries: tuple[str, ...] = ()
    enriched: bool = False
    enrich_error: str = ""


@core.record
class DupAssessment:
    """An operator/agent behavioral triage verdict recorded for a bug draft."""

    verdict: str
    match: str = ""
    reason: str = ""
    assessed_at: str = ""


@core.record
class DupSearchResult:
    """Complete result of one defect duplicate check."""

    status: str
    checked_at: str = ""
    project: str = ""
    excluded_keys: tuple[str, ...] = ()
    truncated: bool = False
    errors: tuple[str, ...] = ()
    skip_reason: str = ""
    queries: tuple[JsonObj, ...] = ()
    items: tuple[JsonObj, ...] = ()
    assessment: JsonObj | None = None


def _candidate_dict(c: DupCandidate) -> JsonObj:
    out: JsonObj = {
        "key": c.key,
        "summary": c.summary,
        "status": c.status,
        "status_category": c.status_category,
        "resolution": c.resolution,
        "lifecycle": c.lifecycle,
        "issuetype": c.issuetype,
        "priority": c.priority,
        "labels": list(c.labels),
        "components": list(c.components),
        "updated": c.updated,
        "description": c.description,
        "issuelinks": list(c.issuelinks),
        "matched_queries": list(c.matched_queries),
        "enriched": c.enriched,
    }
    if c.enrich_error:
        out["enrich_error"] = c.enrich_error
    return out


def _result_dict(r: DupSearchResult) -> JsonObj:
    return {
        "version": 2,
        "status": r.status,
        "checked_at": r.checked_at,
        "project": r.project,
        "excluded_keys": list(r.excluded_keys),
        "truncated": r.truncated,
        "errors": list(r.errors),
        "skip_reason": r.skip_reason,
        "queries": list(r.queries),
        "items": list(r.items),
        "assessment": r.assessment,
    }


# ---------- signal extraction ----------
def _section_text(md_text: str, headings: Sequence[str]) -> str:
    parts = []
    for h in headings:
        m = re.search(rf"(?im)^#{{1,6}}\s+{re.escape(h)}\s*$\n(.*?)(?=^#{{1,6}}\s|\Z)", md_text, re.S)
        if m and m.group(1).strip():
            parts.append(m.group(1).strip())
    return "\n".join(parts)


def _strip_volatile(text: str) -> str:
    """Replace UUIDs, URL hosts, and numeric path IDs before tokenizing."""
    s = UUID_RE.sub(" ", str(text or ""))
    s = re.sub(r"https?://[^\s/]+", " ", s)
    return re.sub(r"(/[^\s`'\"→>]+)", lambda m: core.mask_ids(m.group(1)) or " ", s)


def _tokenize_ranked(text: str) -> tuple[list[str], list[str]]:
    """Return (domain_tokens, filler_tokens), deduplicated in text order."""
    cleaned = _strip_volatile(text)
    domain: list[str] = []
    filler: list[str] = []
    seen: set[str] = set()
    for raw in re.findall(r"[A-Za-z0-9]+", cleaned):
        low = raw.lower()
        if raw.isdigit():
            cands = [raw] if (raw in HTTP_CODES or 2 <= len(raw) <= 4) else []
        elif low in SHORT_TOKENS:
            cands = [low]
        elif HEX_ID_RE.fullmatch(raw) and any(c.isdigit() for c in raw) and any(c.isalpha() for c in raw):
            cands = []
        else:
            parts = [p.lower() for p in CAMEL_RE.findall(raw)]
            cands = parts if len(parts) > 1 else [low]
        for w in cands:
            if w in seen or w in STOP_WORDS or w in PATH_NOISE:
                continue
            ok = (
                w in SHORT_TOKENS
                or w in HTTP_CODES
                or (w.isdigit() and 2 <= len(w) <= 4)
                or (len(w) >= 3 and not w.isdigit())
            )
            if not ok:
                continue
            seen.add(w)
            if w in FILLER_VERBS:
                filler.append(w)
            else:
                domain.append(w)
    return domain, filler


def _route_terms(raw_routes: Sequence[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_routes:
        if not raw:
            continue
        norm = core.mask_ids(core.norm_route(str(raw).split("?", 1)[0].split("#", 1)[0]))
        for seg in norm.split("/"):
            if not seg or seg == ":id":
                continue
            seg = seg.rsplit(".", 1)[0] if "." in seg else seg
            for tok in re.findall(r"[A-Za-z0-9]+", seg):
                for part in (p.lower() for p in CAMEL_RE.findall(tok)):
                    if part in seen or part in PATH_NOISE or part in STOP_WORDS or part.isdigit():
                        continue
                    if len(part) >= 3 or part in SHORT_TOKENS:
                        seen.add(part)
                        out.append(part)
    return out


def _extract_errors_and_endpoints(text: str, entry: Mapping[str, Any] | None) -> tuple[list[str], list[str], list[str]]:
    """Extract (error_signatures, endpoint_tokens, discovered_routes) from full text + run entry."""
    errs: list[str] = []
    eps: list[str] = []
    routes: list[str] = []
    blob = str(text or "")
    if entry:
        blob = "\n".join(x for x in (blob, str(entry.get("endpoint") or ""), str(entry.get("symptom") or "")) if x)
    for m in ERROR_CLASS_RE.finditer(blob):
        cls_name = m.group(0)
        if cls_name not in errs:
            errs.append(cls_name)
    for m in GRAPHQL_OP_RE.finditer(blob):
        op = m.group(1)
        if op not in eps:
            eps.append(op)
    for m in ENDPOINT_RE.finditer(blob):
        raw_path, code = m.group(1), m.group(2) or ""
        routes.append(raw_path)
        segs = _route_terms([raw_path])
        if segs:
            tok = f"{segs[-1]} {code}".strip() if code in HTTP_CODES else segs[-1]
            if tok not in eps:
                eps.append(tok)
            for s in segs:
                if s not in eps:
                    eps.append(s)
        if code in HTTP_CODES and code not in errs:
            errs.append(code)
    for m in ROUTE_LINE_RE.finditer(str(text or "")):
        routes.append(m.group(1))
    for m in PATH_RE.finditer(str(text or "")):
        p = m.group(0).rstrip(".,;:!?")
        if p.split("/")[1:2] not in (["home"], ["tmp"], ["Users"], ["var"], ["mnt"], ["opt"], ["srv"]):
            routes.append(p)
    return errs[:6], eps[:6], routes


def extract_signals(
    text: str = "",
    *,
    title: str = "",
    draft: bug_draft.Draft | None = None,
    route: str = "",
    entry: Mapping[str, Any] | None = None,
    failed_cases: Sequence[Mapping[str, Any]] = (),
    extra_searches: Sequence[str] = (),
) -> DefectSignals:
    """Extract structured title, area, error, endpoint, symptom, and caller-expansion signals. `draft`: `text` read
    as a bug draft (bug_draft.parse): its title and its Actual, Expected and Notes stand in for the ones this reads
    from free text (a report, a description) by their headings."""
    raw = str(text or "")
    head = re.match(r"^\s*#\s+(.+)", raw)
    resolved_title = (
        str(title or "").strip()
        or (draft.title if draft else "")
        or (head.group(1).strip() if head else "")
        or str((entry or {}).get("title") or "").strip()
        or (raw.strip().splitlines()[0].strip() if raw.strip() else "")
    )
    t_dom, t_fill = _tokenize_ranked(resolved_title)
    title_terms = tuple((t_dom + t_fill)[:8])

    errs, eps, found_routes = _extract_errors_and_endpoints(raw, entry)
    all_routes = [
        route,
        str((entry or {}).get("route") or ""),
        *(str(c.get("route") or "") for c in failed_cases),
        *found_routes,
    ]
    area_terms = tuple(_route_terms(all_routes)[:6])

    body_parts = [
        "\n".join(x for x in (draft.actual, draft.expected, draft.notes) if x)
        if draft
        else _section_text(
            raw,
            ("Actual", "Actual Behavior", "Summary", "Expected", "Expected Behavior", "Additional Findings", "Notes"),
        ),
        str((entry or {}).get("symptom") or ""),
        " ".join(
            f"{c.get('title') or ''} {c.get('note') or ''} {c.get('actual') or ''}"
            for c in failed_cases
            if isinstance(c, dict)
        ),
    ]
    body_blob = "\n".join(p for p in body_parts if p.strip())
    if not body_blob and "\n" in raw:
        body_blob = raw.split("\n", 1)[1]
    s_dom, s_fill = _tokenize_ranked(body_blob)
    top_title = set(title_terms[:6])
    sym_distinct = [w for w in s_dom + s_fill if w not in top_title]
    symptom_terms = tuple((sym_distinct or s_dom)[:10])
    extra_terms = tuple(p for p in (escape_jql_phrase(x) for x in extra_searches) if p)
    return DefectSignals(
        title=resolved_title,
        title_terms=title_terms,
        area_terms=area_terms,
        error_signatures=tuple(errs),
        endpoint_tokens=tuple(eps),
        symptom_terms=symptom_terms,
        extra_terms=extra_terms,
    )


# ---------- JQL safety and query building ----------
def escape_jql_phrase(phrase: str) -> str:
    """Turn untrusted text into plain JQL-safe search words (no quotes, slashes, Lucene operators, or AND/OR/NOT)."""
    words: list[str] = []
    for raw in JQL_WORD_RE.findall(str(phrase or "")):
        w = raw.strip("._-")
        if not w or w.upper() in JQL_KEYWORDS:
            continue
        words.append(w)
        if len(words) >= 6:
            break
    return core.short(" ".join(words), 80).rstrip("…").strip()


def _clean_projects(projects: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for p in projects:
        k = str(p or "").strip().upper()
        if PROJECT_RE.fullmatch(k) and k not in out:
            out.append(k)
    return tuple(out)


def _clean_excludes(keys: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for k in keys:
        u = str(k or "").strip().upper()
        if workspace.KEY_RE.fullmatch(u) and u not in out:
            out.append(u)
    return tuple(out)


def _project_clause(projects: tuple[str, ...]) -> str:
    return f"project = {projects[0]}" if len(projects) == 1 else f"project in ({', '.join(projects)})"


def _jql_clause(phrase: str) -> str:
    safe = escape_jql_phrase(phrase)
    return f'text ~ "{safe}"' if safe else ""


def _core_clauses(signals: DefectSignals) -> list[str]:
    """Up to 3 OR-joined 2-word pairs from core title + area terms (degrading gracefully on short inputs)."""
    core_terms = list(signals.title_terms[:4])
    if signals.area_terms and signals.area_terms[0] not in core_terms[:3]:
        if len(core_terms) < 3:
            core_terms.append(signals.area_terms[0])
        elif core_terms and core_terms[-1] in FILLER_VERBS:
            core_terms[-1] = signals.area_terms[0]
    if not core_terms:
        core_terms = list(
            signals.area_terms[:3]
            or signals.symptom_terms[:3]
            or signals.error_signatures[:2]
            or signals.endpoint_tokens[:2]
        )
    phrases: list[str] = []
    if len(core_terms) >= 3:
        pairs = [(core_terms[0], core_terms[1]), (core_terms[0], core_terms[2]), (core_terms[1], core_terms[2])]
        phrases = [f"{a} {b}" for a, b in pairs]
    elif len(core_terms) == 2:
        phrases = [f"{core_terms[0]} {core_terms[1]}"]
        if signals.area_terms and signals.area_terms[0] not in core_terms:
            phrases.append(f"{signals.area_terms[0]} {core_terms[0]}")
    elif len(core_terms) == 1:
        phrases = [core_terms[0]]
    return list(dict.fromkeys(c for c in (_jql_clause(p) for p in phrases) if c))[:3]


def _context_clauses(signals: DefectSignals, core_set: set[str]) -> list[str]:
    """Up to 4 OR-joined clauses from error signatures, endpoints, and area + non-title symptoms."""
    phrases: list[str] = []
    for err in signals.error_signatures:
        if not err.isdigit():
            phrases.append(err)
    for ep in signals.endpoint_tokens:
        if ep not in phrases:
            phrases.append(ep)
    anchor = (signals.area_terms or signals.title_terms)[:1]
    if signals.symptom_terms:
        if anchor and signals.symptom_terms[0] != anchor[0]:
            phrases.append(f"{anchor[0]} {signals.symptom_terms[0]}")
        if len(signals.symptom_terms) >= 2:
            phrases.append(f"{signals.symptom_terms[0]} {signals.symptom_terms[1]}")
        elif not anchor:
            phrases.append(signals.symptom_terms[0])
    out = []
    for p in phrases:
        c = _jql_clause(p)
        if c and c not in core_set and c not in out:
            out.append(c)
        if len(out) >= 4:
            break
    return out


def _wrap_or(clauses: Sequence[str]) -> str:
    return clauses[0] if len(clauses) == 1 else f"({' OR '.join(clauses)})"


def build_queries(
    signals: DefectSignals,
    projects: Sequence[str],
    exclude_keys: Sequence[str] = (),
    *,
    extra_only: bool = False,
) -> list[SearchQuery]:
    """Build Q1 open_core, Q2 open_context, Q3 resolved_bugs, and optional Q5 agent_expansion queries."""
    projs = _clean_projects(projects)
    if not projs:
        return []
    excl = "".join(f" AND key != {k}" for k in _clean_excludes(exclude_keys))
    p_clause = _project_clause(projs)
    queries: list[SearchQuery] = []

    if not extra_only:
        q1_clauses = _core_clauses(signals)
        q2_clauses = _context_clauses(signals, set(q1_clauses))
        if q1_clauses:
            queries.append(
                SearchQuery(
                    purpose="open_core",
                    jql=f"{p_clause} AND type = Bug AND statusCategory != Done AND {_wrap_or(q1_clauses)}{excl} ORDER BY updated DESC",
                    limit=OPEN_LIMIT,
                )
            )
        if q2_clauses:
            queries.append(
                SearchQuery(
                    purpose="open_context",
                    jql=f"{p_clause} AND type = Bug AND statusCategory != Done AND {_wrap_or(q2_clauses)}{excl} ORDER BY updated DESC",
                    limit=OPEN_LIMIT,
                )
            )
        q3_clauses = list(dict.fromkeys([*q1_clauses[:2], *q2_clauses[:2], *q1_clauses[2:], *q2_clauses[2:]]))[:4]
        if q3_clauses:
            queries.append(
                SearchQuery(
                    purpose="resolved_bugs",
                    jql=f"{p_clause} AND type = Bug AND statusCategory = Done AND {_wrap_or(q3_clauses)}{excl} ORDER BY updated DESC",
                    limit=RESOLVED_LIMIT,
                    resolved=True,
                )
            )

    extra_clauses = list(dict.fromkeys(c for c in (_jql_clause(p) for p in signals.extra_terms[:4]) if c))
    if extra_clauses:
        wrapped = _wrap_or(extra_clauses)
        queries.append(
            SearchQuery(
                purpose="agent_expansion_open",
                jql=f"{p_clause} AND type = Bug AND statusCategory != Done AND {wrapped}{excl} ORDER BY updated DESC",
                limit=OPEN_LIMIT,
            )
        )
        queries.append(
            SearchQuery(
                purpose="agent_expansion_resolved",
                jql=f"{p_clause} AND type = Bug AND statusCategory = Done AND {wrapped}{excl} ORDER BY updated DESC",
                limit=RESOLVED_LIMIT,
                resolved=True,
            )
        )
    return queries


def build_fallback_query(
    signals: DefectSignals,
    projects: Sequence[str],
    exclude_keys: Sequence[str] = (),
    *,
    extra_only: bool = False,
) -> SearchQuery | None:
    """Conditional Q4 untyped fallback (no `type = Bug`, covers open + resolved non-Bug defect types)."""
    projs = _clean_projects(projects)
    if not projs:
        return None
    excl = "".join(f" AND key != {k}" for k in _clean_excludes(exclude_keys))
    p_clause = _project_clause(projs)
    if extra_only and signals.extra_terms:
        clauses = list(dict.fromkeys(c for c in (_jql_clause(p) for p in signals.extra_terms[:3]) if c))
    else:
        q1 = _core_clauses(signals)
        q2 = _context_clauses(signals, set(q1))
        extra = [_jql_clause(p) for p in signals.extra_terms[:2]]
        clauses = list(dict.fromkeys(c for c in [*q1[:2], *q2[:1], *extra] if c))[:3]
    if not clauses:
        return None
    return SearchQuery(
        purpose="untyped_fallback",
        jql=f"{p_clause} AND {_wrap_or(clauses)}{excl} ORDER BY updated DESC",
        limit=FALLBACK_LIMIT,
    )


# ---------- Phase 1 discovery + Phase 2 selective enrichment ----------
def _candidate_from_search(item: JsonObj, purpose: str) -> DupCandidate | None:
    key = str(item.get("key") or "").strip().upper()
    if not workspace.KEY_RE.fullmatch(key):
        return None
    fields = f if isinstance(f := item.get("fields"), dict) else item
    lifecycle, st_name, st_cat, res_name = jira.classify_jira_state(fields.get("status"), fields.get("resolution"))
    summary = scrub.redact(" ".join(str(fields.get("summary") or "").split()))[:200]
    return DupCandidate(
        key=key,
        summary=summary,
        status=st_name,
        status_category=st_cat,
        resolution=res_name,
        lifecycle=lifecycle,
        issuetype=jira.field_name(fields.get("issuetype")),
        priority=jira.field_name(fields.get("priority")),
        updated=str(fields.get("updated") or "")[:10],
        matched_queries=(purpose,),
        enriched=False,
    )


def _run_search_query(acli: str, query: SearchQuery, exclude_set: set[str]) -> tuple[JsonObj, list[DupCandidate], str]:
    """Execute one read-only `acli jira workitem search` with default fields (never rejected updated/resolution)."""
    data, err = jira.acli_json(
        acli,
        ["jira", "workitem", "search", "--jql", query.jql, "--limit", str(query.limit), "--json"],
        timeout=60,
    )
    if err is None and (soft := jira.search_error(data)):
        data, err = None, soft
    if err:
        kind = jira.classify_acli_error(err)
        rec: JsonObj = {
            "purpose": query.purpose,
            "jql": query.jql,
            "count": 0,
            "limit": query.limit,
            "truncated": False,
            "error": scrub.redact(err),
        }
        return rec, [], kind
    raw_items = jira.items(data)
    truncated = jira.search_truncated(data, len(raw_items), query.limit)
    cands: list[DupCandidate] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        cand = _candidate_from_search(raw, query.purpose)
        if cand is not None and cand.key not in exclude_set:
            cands.append(cand)
    rec = {
        "purpose": query.purpose,
        "jql": query.jql,
        "count": len(cands),
        "limit": query.limit,
        "truncated": truncated,
        "error": "",
    }
    return rec, cands, ""


def _merge_candidate(existing: DupCandidate | None, incoming: DupCandidate) -> DupCandidate:
    if existing is None:
        return incoming
    matched = tuple(dict.fromkeys([*existing.matched_queries, *incoming.matched_queries]))
    return DupCandidate(
        key=existing.key,
        summary=existing.summary or incoming.summary,
        status=existing.status or incoming.status,
        status_category=existing.status_category or incoming.status_category,
        resolution=existing.resolution or incoming.resolution,
        lifecycle=existing.lifecycle if existing.status else incoming.lifecycle,
        issuetype=existing.issuetype or incoming.issuetype,
        priority=existing.priority or incoming.priority,
        labels=existing.labels or incoming.labels,
        components=existing.components or incoming.components,
        updated=existing.updated or incoming.updated,
        description=existing.description or incoming.description,
        issuelinks=existing.issuelinks or incoming.issuelinks,
        matched_queries=matched,
        enriched=existing.enriched or incoming.enriched,
        enrich_error=existing.enrich_error or incoming.enrich_error,
    )


def _rank_key(cand: DupCandidate, signal_tokens: set[str]) -> tuple[int, int, int, str]:
    sum_dom, sum_fill = _tokenize_ranked(cand.summary)
    overlap = len(signal_tokens & set(sum_dom + sum_fill))
    kind = cand.issuetype.strip().lower()
    type_pref = 2 if (not kind or kind in DEFECT_TYPES) else (0 if kind in NON_DEFECT_TYPES else 1)
    return (-len(cand.matched_queries), -overlap, -type_pref, cand.key)


def _select_shortlist(cands: Mapping[str, DupCandidate], signals: DefectSignals) -> tuple[list[str], list[str]]:
    """Return (shortlisted_keys_to_enrich, all_ranked_keys) with balanced open/resolved slot reservation."""
    sig_tokens = set(
        signals.title_terms
        + signals.area_terms
        + signals.symptom_terms
        + tuple(e.lower() for e in signals.error_signatures)
    )
    ranked = sorted(cands.values(), key=lambda c: _rank_key(c, sig_tokens))
    open_keys = [c.key for c in ranked if c.lifecycle == "open"]
    closed_keys = [c.key for c in ranked if c.lifecycle != "open"]
    picked = open_keys[:ENRICH_OPEN_SLOTS] + closed_keys[:ENRICH_RESOLVED_SLOTS]
    if len(picked) < ENRICH_CAP:
        picked_set = set(picked)
        for k in open_keys[ENRICH_OPEN_SLOTS:] + closed_keys[ENRICH_RESOLVED_SLOTS:]:
            if k not in picked_set:
                picked.append(k)
                picked_set.add(k)
                if len(picked) >= ENRICH_CAP:
                    break
    return picked, [c.key for c in ranked]


def _apply_view(
    cand: DupCandidate | None, key: str, data: JsonObj | None, err: str | None, tag: str = ""
) -> DupCandidate:
    matched = tuple(dict.fromkeys([*(cand.matched_queries if cand else ()), *([tag] if tag else [])]))
    if err or not isinstance(data, dict):
        base = cand or DupCandidate(key=key, matched_queries=matched)
        return DupCandidate(
            key=base.key,
            summary=base.summary,
            status=base.status,
            status_category=base.status_category,
            resolution=base.resolution,
            lifecycle=base.lifecycle,
            issuetype=base.issuetype,
            priority=base.priority,
            labels=base.labels,
            components=base.components,
            updated=base.updated,
            description=base.description,
            issuelinks=base.issuelinks,
            matched_queries=matched,
            enriched=False,
            enrich_error=scrub.redact(err or "failed to view work item"),
        )
    fields = f if isinstance(f := data.get("fields"), dict) else data
    lifecycle, st_name, st_cat, res_name = jira.classify_jira_state(fields.get("status"), fields.get("resolution"))
    summary = scrub.redact(" ".join(str(fields.get("summary") or (cand.summary if cand else "")).split()))[:200]
    raw_desc = fields.get("description")
    desc_text = jira.adf_text(raw_desc) if isinstance(raw_desc, dict) else str(raw_desc or "")
    desc_clean = scrub.redact(re.sub(r"\n{3,}", "\n\n", desc_text).strip())
    if len(desc_clean) > DESCRIPTION_CAP:
        desc_clean = desc_clean[:DESCRIPTION_CAP] + "…"
    labels = tuple(scrub.redact(str(x)) for x in (fields.get("labels") or []) if isinstance(x, str))[:10]
    comps = tuple(scrub.redact(jira.field_name(x)) for x in (fields.get("components") or []) if jira.field_name(x))[:10]
    links = tuple(scrub.redact_json(jira.trim_links(fields.get("issuelinks"))))
    return DupCandidate(
        key=key,
        summary=summary,
        status=st_name,
        status_category=st_cat,
        resolution=res_name,
        lifecycle=lifecycle,
        issuetype=jira.field_name(fields.get("issuetype")) or (cand.issuetype if cand else ""),
        priority=jira.field_name(fields.get("priority")) or (cand.priority if cand else ""),
        labels=labels,
        components=comps,
        updated=str(fields.get("updated") or (cand.updated if cand else ""))[:10],
        description=desc_clean,
        issuelinks=links,
        matched_queries=matched,
        enriched=True,
    )


def _dup_link_targets(cands: Mapping[str, DupCandidate], exclude_set: set[str]) -> list[tuple[str, str]]:
    """Return up to MAX_DUP_LINKS `(target_key, source_key)` pairs from enriched `resolved_rejected` candidates."""
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()
    for cand in cands.values():
        if not cand.enriched or cand.lifecycle != "resolved_rejected":
            continue
        for link in cand.issuelinks:
            if "duplicate" not in str(link.get("type") or "").lower():
                continue
            target = str(link.get("key") or "").strip().upper()
            if not workspace.KEY_RE.fullmatch(target) or target in exclude_set or target in seen:
                continue
            existing = cands.get(target)
            if existing is not None and existing.enriched:
                continue
            seen.add(target)
            targets.append((target, cand.key))
            if len(targets) >= MAX_DUP_LINKS:
                return targets
    return targets


def _skipped_result(reason: str, projects: tuple[str, ...], excludes: tuple[str, ...]) -> JsonObj:
    return _result_dict(
        DupSearchResult(
            status="skipped",
            checked_at=core.now(),
            project=",".join(projects),
            excluded_keys=excludes,
            skip_reason=reason,
        )
    )


def _failed_auth_result(
    auth_err: str, projects: tuple[str, ...], excludes: tuple[str, ...], queries: list[JsonObj]
) -> JsonObj:
    msg = f"Jira authentication failed ({scrub.redact(auth_err)}): run `acli jira auth login`"
    return _result_dict(
        DupSearchResult(
            status="failed",
            checked_at=core.now(),
            project=",".join(projects),
            excluded_keys=excludes,
            errors=(msg,),
            queries=tuple(queries),
        )
    )


def _finalize_draft(
    projects: tuple[str, ...],
    excludes: tuple[str, ...],
    q_recs: list[JsonObj],
    cands: dict[str, DupCandidate],
    ordered_keys: list[str],
    linked_keys: list[str],
) -> JsonObj:
    errors = [q["error"] for q in q_recs if q.get("error")]
    succeeded = sum(1 for q in q_recs if not q.get("error"))
    truncated = any(bool(q.get("truncated")) for q in q_recs)
    final_keys: list[str] = []
    for k in [*ordered_keys, *linked_keys]:
        if k in cands and k not in final_keys:
            final_keys.append(k)
    enriched_first = [k for k in final_keys if cands[k].enriched] + [k for k in final_keys if not cands[k].enriched]
    kept = [cands[k] for k in enriched_first[:MAX_CANDIDATES]]
    enrich_errs = [f"view {c.key}: {c.enrich_error}" for c in kept if c.enrich_error]
    all_errors = tuple(dict.fromkeys([*errors, *enrich_errs]))
    if succeeded == 0:
        status = "failed"
    elif errors or truncated or enrich_errs:
        status = "partial"
    else:
        status = "complete"
    return _result_dict(
        DupSearchResult(
            status=status,
            checked_at=core.now(),
            project=",".join(projects),
            excluded_keys=excludes,
            truncated=truncated,
            errors=all_errors,
            queries=tuple(q_recs),
            items=tuple(_candidate_dict(c) for c in kept),
        )
    )


def search_batch(signals_by_id: Mapping[str, DefectSignals], options: SearchOptions) -> dict[str, JsonObj]:
    """Run context-aware Jira duplicate discovery & enrichment across a batch of defects using one bounded pool
    (max_workers=6) and cross-draft `workitem view` deduplication."""
    from concurrent.futures import ThreadPoolExecutor

    projects = _clean_projects(options.projects)
    excludes = _clean_excludes(options.exclude_keys)
    exclude_set = set(excludes)
    acli = options.acli or jira.acli_path() or ""
    out: dict[str, JsonObj] = {}
    if not signals_by_id:
        return out
    if not acli:
        return {bid: _skipped_result("no_acli", projects, excludes) for bid in signals_by_id}
    if not projects:
        return {bid: _skipped_result("no_project", projects, excludes) for bid in signals_by_id}

    planned: dict[str, list[SearchQuery]] = {}
    effective_sigs: dict[str, DefectSignals] = {}
    opt_extra = tuple(p for p in (escape_jql_phrase(x) for x in options.extra_searches) if p)
    for bid, sig in signals_by_id.items():
        if opt_extra:
            merged_extra = tuple(dict.fromkeys([*sig.extra_terms, *opt_extra]))
            sig = DefectSignals(
                title=sig.title,
                title_terms=sig.title_terms,
                area_terms=sig.area_terms,
                error_signatures=sig.error_signatures,
                endpoint_tokens=sig.endpoint_tokens,
                symptom_terms=sig.symptom_terms,
                extra_terms=merged_extra,
            )
        effective_sigs[bid] = sig
        qs = build_queries(sig, projects, excludes, extra_only=options.extra_only)
        if not qs:
            out[bid] = _skipped_result("no_terms", projects, excludes)
        else:
            planned[bid] = qs
    if not planned:
        return out

    q_recs: dict[str, list[JsonObj]] = {bid: [] for bid in planned}
    q_err_kinds: dict[str, list[str]] = {bid: [] for bid in planned}
    cands: dict[str, dict[str, DupCandidate]] = {bid: {} for bid in planned}
    auth_err = ""

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        # Wave 1: Primary discovery queries (Q1, Q2, Q3, Q5) across all active drafts
        futs = [(bid, pool.submit(_run_search_query, acli, q, exclude_set)) for bid, qs in planned.items() for q in qs]
        for bid, fut in futs:
            rec, found, kind = fut.result()
            q_recs[bid].append(rec)
            if kind:
                q_err_kinds[bid].append(kind)
                if kind == "auth" and not auth_err:
                    auth_err = rec["error"]
            for c in found:
                cands[bid][c.key] = _merge_candidate(cands[bid].get(c.key), c)
        if auth_err:
            for bid in planned:
                out[bid] = _failed_auth_result(auth_err, projects, excludes, q_recs[bid])
            return out

        # Wave 1b: Conditional untyped fallback (Q4) when a query error occurred OR unique open hits < 3
        fb_futs = []
        for bid in planned:
            open_hits = sum(1 for c in cands[bid].values() if c.lifecycle == "open")
            needs_fb = ("query" in q_err_kinds[bid]) or (open_hits < MIN_OPEN_BEFORE_FALLBACK)
            if needs_fb:
                fb = build_fallback_query(effective_sigs[bid], projects, excludes, extra_only=options.extra_only)
                if fb is not None:
                    fb_futs.append((bid, pool.submit(_run_search_query, acli, fb, exclude_set)))
        for bid, fut in fb_futs:
            rec, found, kind = fut.result()
            q_recs[bid].append(rec)
            if kind:
                q_err_kinds[bid].append(kind)
                if kind == "auth" and not auth_err:
                    auth_err = rec["error"]
            for c in found:
                cands[bid][c.key] = _merge_candidate(cands[bid].get(c.key), c)
        if auth_err:
            for bid in planned:
                out[bid] = _failed_auth_result(auth_err, projects, excludes, q_recs[bid])
            return out

        # Wave 2: Selective enrichment (top K=6 per draft, deduplicated across drafts)
        shortlists: dict[str, list[str]] = {}
        ordered_all: dict[str, list[str]] = {}
        linked_all: dict[str, list[str]] = {bid: [] for bid in planned}
        view_cache: dict[str, tuple[JsonObj | None, str | None]] = {}

        if options.enrich:
            to_view: list[str] = []
            for bid in planned:
                if any(not q.get("error") for q in q_recs[bid]) and cands[bid]:
                    picked, ranked = _select_shortlist(cands[bid], effective_sigs[bid])
                    shortlists[bid], ordered_all[bid] = picked, ranked
                    for k in picked:
                        if k not in to_view:
                            to_view.append(k)
                else:
                    shortlists[bid], ordered_all[bid] = [], []
            if to_view:
                v_futs = {
                    k: pool.submit(jira.view_workitem, acli, k, VIEW_FIELDS, VIEW_FALLBACK_FIELDS, 30) for k in to_view
                }
                for k, v_fut in v_futs.items():
                    view_cache[k] = v_fut.result()
                for bid, picked in shortlists.items():
                    for k in picked:
                        data, err = view_cache[k]
                        cands[bid][k] = _apply_view(cands[bid][k], k, data, err)

            # Wave 3: 1-hop `Duplicate` link following from enriched resolved_rejected candidates
            link_map: dict[str, list[tuple[str, str]]] = {}
            extra_views: list[str] = []
            for bid in planned:
                targets = _dup_link_targets(cands[bid], exclude_set)
                link_map[bid] = targets
                for target, _ in targets:
                    if target not in view_cache and target not in extra_views:
                        extra_views.append(target)
            if extra_views:
                l_futs = {
                    k: pool.submit(jira.view_workitem, acli, k, VIEW_FIELDS, VIEW_FALLBACK_FIELDS, 30)
                    for k in extra_views
                }
                for k, l_fut in l_futs.items():
                    view_cache[k] = l_fut.result()
            for bid, targets in link_map.items():
                for target, src_key in targets:
                    data, err = view_cache[target]
                    cands[bid][target] = _apply_view(
                        cands[bid].get(target), target, data, err, tag=f"duplicate_link:{src_key}"
                    )
                    linked_all[bid].append(target)
        else:
            for bid in planned:
                _, ordered_all[bid] = _select_shortlist(cands[bid], effective_sigs[bid])

    for bid in planned:
        out[bid] = _finalize_draft(projects, excludes, q_recs[bid], cands[bid], ordered_all[bid], linked_all[bid])
    return out


def search_duplicates(signals: DefectSignals, options: SearchOptions) -> JsonObj:
    """Run context-aware Jira duplicate discovery & enrichment for a single defect."""
    return search_batch({"_single": signals}, options)["_single"]


# ---------- v2 persistence, v1 compatibility, merging & assessments ----------
def _clean_item(raw: Any) -> JsonObj | None:
    if not isinstance(raw, dict) or not raw.get("key"):
        return None
    key = str(raw["key"]).strip().upper()
    if not key:
        return None
    out: JsonObj = {
        "key": key,
        "summary": scrub.redact(" ".join(str(raw.get("summary") or "").split()))[:200],
        "status": str(raw.get("status") or ""),
        "status_category": str(raw.get("status_category") or ""),
        "resolution": str(raw.get("resolution") or ""),
        "lifecycle": str(raw.get("lifecycle") or "open"),
        "issuetype": str(raw.get("issuetype") or ""),
        "priority": str(raw.get("priority") or ""),
        "labels": [str(x) for x in (raw.get("labels") or []) if isinstance(x, str)],
        "components": [str(x) for x in (raw.get("components") or []) if isinstance(x, str)],
        "updated": str(raw.get("updated") or "")[:10],
        "description": str(raw.get("description") or ""),
        "issuelinks": [x for x in (raw.get("issuelinks") or []) if isinstance(x, dict)],
        "matched_queries": [str(x) for x in (raw.get("matched_queries") or []) if isinstance(x, str)],
        "enriched": bool(raw.get("enriched", False)),
    }
    if raw.get("enrich_error"):
        out["enrich_error"] = str(raw["enrich_error"])
    return out


def normalize_entry(raw: Any) -> JsonObj:
    """Normalize a v2 entry or legacy v1 list (`[{key, summary}]`) into a uniform dict."""
    if isinstance(raw, list):
        items = [c for x in raw if (c := _clean_item(x)) is not None]
        return {
            "version": 1,
            "status": "legacy",
            "checked_at": "",
            "project": "",
            "excluded_keys": [],
            "truncated": False,
            "errors": [],
            "skip_reason": "",
            "queries": [],
            "items": items,
            "assessment": None,
        }
    if isinstance(raw, dict) and ("status" in raw or "items" in raw):
        items = [c for x in (raw.get("items") or []) if (c := _clean_item(x)) is not None]
        assess = raw.get("assessment") if isinstance(raw.get("assessment"), dict) else None
        ver = 1 if raw.get("version") == 1 or raw.get("status") == "legacy" else 2
        return {
            "version": ver,
            "status": str(raw.get("status") or ("legacy" if ver == 1 else "complete")),
            "checked_at": str(raw.get("checked_at") or ""),
            "project": str(raw.get("project") or ""),
            "excluded_keys": [str(k) for k in (raw.get("excluded_keys") or []) if isinstance(k, str)],
            "truncated": bool(raw.get("truncated", False)),
            "errors": [str(e) for e in (raw.get("errors") or []) if isinstance(e, str)],
            "skip_reason": str(raw.get("skip_reason") or ""),
            "queries": [q for q in (raw.get("queries") or []) if isinstance(q, dict)],
            "items": items,
            "assessment": assess,
        }
    return normalize_entry([])


def load_dups(run_dir: str | Path) -> dict[str, JsonObj]:
    """Read `<run-folder>/.data/jira-dups.json` (v2 or legacy v1) into `{BUG-n: normalized_entry}`."""
    raw, _ = run_folder.read(run_folder.jira_dups(run_dir))
    if not isinstance(raw, dict):
        return {}
    if raw.get("version") == 2:
        bugs = raw.get("bugs")
        if not isinstance(bugs, dict):
            return {}
        return {str(bid): normalize_entry(val) for bid, val in bugs.items() if isinstance(bid, str)}
    return {str(bid): normalize_entry(val) for bid, val in raw.items() if isinstance(bid, str)}


def save_dups_v2(run_dir: str | Path, entries: Mapping[str, JsonObj]) -> JsonObj:
    """Persist v2 duplicate records into `<run-folder>/.data/jira-dups.json`, preserving unrelated bug entries."""
    existing = load_dups(run_dir)
    for bid, val in entries.items():
        existing[str(bid)] = normalize_entry(val)
    doc: JsonObj = {"version": 2, "bugs": existing}
    core.write(run_folder.jira_dups(run_dir), json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return doc


def is_usable_cache(entry: JsonObj | None, project: str) -> bool:
    """True only for v2 entries with status complete/partial, matching project, and enriched items (or 0 hits)."""
    if not isinstance(entry, dict):
        return False
    if entry.get("version") != 2 or entry.get("status") not in ("complete", "partial"):
        return False
    want = str(project or "").strip().upper()
    if want:
        have = {p.strip().upper() for p in str(entry.get("project") or "").split(",") if p.strip()}
        if want not in have:
            return False
    items = entry.get("items") or []
    return not items or any(bool(it.get("enriched")) for it in items if isinstance(it, dict))


def merge_entry(existing: JsonObj | None, addition: JsonObj) -> JsonObj:
    """Merge follow-up `--search` expansion results into an existing entry without losing prior hits or queries."""
    if not existing or existing.get("version") != 2 or existing.get("status") in ("failed", "skipped"):
        base = normalize_entry(addition)
        if existing and isinstance(existing.get("assessment"), dict) and base.get("assessment") is None:
            base["assessment"] = existing["assessment"]
        return base
    old, new = normalize_entry(existing), normalize_entry(addition)
    by_key: dict[str, JsonObj] = {}
    order: list[str] = []
    for item in [*old["items"], *new["items"]]:
        k = item["key"]
        if k not in by_key:
            by_key[k] = dict(item)
            order.append(k)
        else:
            prev = by_key[k]
            merged_mq = list(dict.fromkeys([*prev.get("matched_queries", []), *item.get("matched_queries", [])]))
            winner = dict(item) if item.get("enriched") and not prev.get("enriched") else dict(prev)
            winner["matched_queries"] = merged_mq
            by_key[k] = winner
    queries = [*old["queries"], *new["queries"]]
    extra_errs = (
        [f"follow-up search skipped ({new['skip_reason']})"]
        if new.get("status") == "skipped" and new.get("skip_reason")
        else []
    )
    errors = list(dict.fromkeys([*old["errors"], *new["errors"], *extra_errs]))
    truncated = bool(old["truncated"] or new["truncated"])
    succeeded = sum(1 for q in queries if not q.get("error"))
    items = [by_key[k] for k in order[:MAX_CANDIDATES]]
    enrich_errs = [it for it in items if it.get("enrich_error")]
    status = "failed" if succeeded == 0 else ("partial" if (errors or truncated or enrich_errs) else "complete")
    return {
        "version": 2,
        "status": status,
        "checked_at": new["checked_at"] or old["checked_at"] or core.now(),
        "project": new["project"] or old["project"],
        "excluded_keys": list(dict.fromkeys([*old["excluded_keys"], *new["excluded_keys"]])),
        "truncated": truncated,
        "errors": errors,
        "skip_reason": "",
        "queries": queries,
        "items": items,
        "assessment": new["assessment"] or old["assessment"],
    }


def record_assessment(run_dir: str | Path, bug_id: str, verdict: str, match: str = "", reason: str = "") -> JsonObj:
    """Validate and persist a behavioral duplicate assessment onto `<run-folder>/.data/jira-dups.json`."""
    bid = str(bug_id or "").strip().upper()
    if not BUG_ID_RE.fullmatch(bid):
        raise core.BadInput(f"dup-check: not a bug id: {bug_id!r} (expected BUG-n)")
    v = str(verdict or "").strip().lower()
    if v not in ASSESSMENT_VERDICTS:
        raise core.BadInput(f"dup-check: --assess must be one of {', '.join(ASSESSMENT_VERDICTS)} (got {verdict!r})")
    m = str(match or "").strip().upper()
    if v in MATCH_REQUIRED_VERDICTS and not m:
        raise core.BadInput(f"dup-check: --assess {v} requires --match <JIRA-KEY>")
    if m and not workspace.KEY_RE.fullmatch(m):
        raise core.BadInput(f"dup-check: --match is not a Jira key: {match!r}")
    clean_reason = scrub.redact(" ".join(str(reason or "").split()))[:REASON_CAP]
    existing = load_dups(run_dir).get(bid)
    entry: JsonObj = (
        existing
        if existing and existing.get("version") == 2
        else {
            "version": 2,
            "status": "complete",
            "checked_at": core.now(),
            "project": "",
            "excluded_keys": [],
            "truncated": False,
            "errors": [],
            "skip_reason": "",
            "queries": [],
            "items": list(existing["items"]) if existing else [],
            "assessment": None,
        }
    )
    entry["assessment"] = {
        "verdict": v,
        "match": m,
        "reason": clean_reason,
        "assessed_at": core.now(),
    }
    save_dups_v2(run_dir, {bid: entry})
    return entry


# ---------- human-readable summary ----------
def candidate_badge(item: Mapping[str, Any]) -> str:
    """Short lifecycle label for CLI summaries and Stage 1 known_bugs."""
    lc = str(item.get("lifecycle") or "open")
    st = str(item.get("status") or "")
    res = str(item.get("resolution") or "")
    upd = str(item.get("updated") or "")[:10]
    kind = str(item.get("issuetype") or "")
    prefix = f"{kind}, " if kind and kind.lower() != "bug" else ""
    if lc == "open":
        return f"{prefix}open{', ' + st if st else ''}"
    if lc == "resolved_fixed":
        return f"{prefix}resolved/{res or st or 'fixed'}{', ' + upd if upd else ''}"
    if lc == "resolved_rejected":
        return f"{prefix}prior closed/{res or st or 'rejected'}{', ' + upd if upd else ''}"
    return f"{prefix}closed/{res or st or 'other'}{', ' + upd if upd else ''}"


def format_summary(label: str, entry: Mapping[str, Any], *, handoff_hint: bool = True) -> str:
    """Format one duplicate-check result for concise CLI output."""
    st = str(entry.get("status") or "complete")
    items = entry.get("items") or []
    if st == "skipped":
        why = str(entry.get("skip_reason") or "skipped")
        detail = {
            "no_acli": "acli is not installed",
            "no_project": "no Jira project key (plan ticket or jiraProject in config)",
            "no_terms": "no searchable terms in draft",
            "disabled": "disabled (--no-dup-check)",
        }.get(why, why)
        return f"{label}: not checked against Jira ({detail})"
    if st == "failed":
        why = "; ".join(str(e) for e in (entry.get("errors") or [])) or "search failed"
        return f"{label}: duplicate check failed ({why})"
    note = ""
    if st == "partial":
        reasons = []
        if entry.get("truncated"):
            reasons.append("truncated")
        if entry.get("errors"):
            reasons.append("; ".join(str(e) for e in entry["errors"][:2]))
        note = f" [partial: {', '.join(reasons) or 'incomplete'}]"
    tail = "; qa-mem report --handoff shows them above its filing command" if handoff_hint else ""
    lines = [f"{label}: {len(items)} possible duplicate(s) saved ({st}){note}{tail}"]
    for it in items:
        if not isinstance(it, dict) or not it.get("key"):
            continue
        lines.append(f"  [{candidate_badge(it)}] {it['key']} {it.get('summary') or ''}".rstrip())
    return "\n".join(lines)


# ---------- the dup-check commands and bug-context's search ----------
def _linked_bug_hashes():
    """Hashes of bugs already linked to a Jira key in memory (read-only; never creates the DB)."""
    try:
        con = core.connect_ro()
    except (OSError, core.sqlite3.Error):
        return set()
    if con is None:
        return set()
    try:
        return bug_memory.linked_hashes(con)
    except core.sqlite3.Error:
        return set()
    finally:
        con.close()


def _is_linked_in_memory(bug, linked_hashes):
    if not linked_hashes:
        return False
    h = results.stored_hash(bug)
    return bool(h) and any(full.startswith(h) for full in linked_hashes)


def run_projects(tickets, cfg, explicit="", what="dup-check"):
    """The Jira projects a duplicate search covers: the one `explicit` names (--jira-project), else the plan tickets'
    projects, else config jiraProject; `what`, the command, for errors."""
    if explicit.strip():
        key = explicit.strip().upper()
        if not PROJECT_RE.fullmatch(key):
            raise core.BadInput(f"{what}: --jira-project is not a Jira project key: {explicit!r}")
        return (key,)
    from_tickets = list(
        dict.fromkeys(k.rsplit("-", 1)[0].upper() for k in tickets if workspace.KEY_RE.fullmatch(k.strip().upper()))
    )
    if from_tickets:
        return tuple(from_tickets)
    cfg_proj = str(cfg.get("jiraProject") or "").strip().upper()
    return (cfg_proj,) if PROJECT_RE.fullmatch(cfg_proj) else ()


def save_dups(run_dir, found):
    """Legacy stdin pipe: `found` `{BUG-n: acli search answer}` saved in `<run-folder>/.data/jira-dups.json` as v2 entries,
    dropping the plan's own tickets and detecting soft errors or truncation; returns `{BUG-n: v2_entry}`."""
    plan = results.load_json(run_folder.plan(run_dir), [])
    own = sorted({t["key"].strip().upper() for t in results.plan_tickets(plan if isinstance(plan, dict) else {})})
    own_set = set(own)
    entries = {}
    for bid, data in found.items():
        soft_err = jira.search_error(data)
        if soft_err:
            entries[bid] = _result_dict(
                DupSearchResult(
                    status="failed", checked_at=core.now(), excluded_keys=tuple(own), errors=(scrub.redact(soft_err),)
                )
            )
            continue
        raw_items = jira.items(data)
        truncated = jira.search_truncated(data, len(raw_items), 0)
        kept = []
        for x in raw_items:
            if not isinstance(x, dict) or not x.get("key"):
                continue
            key = str(x.get("key")).strip().upper()
            if not key or key in own_set:
                continue
            f = fd if isinstance(fd := x.get("fields"), dict) else x
            lifecycle, st_name, st_cat, res_name = jira.classify_jira_state(f.get("status"), f.get("resolution"))
            kept.append(
                _candidate_dict(
                    DupCandidate(
                        key=key,
                        summary=scrub.redact(" ".join(str(f.get("summary") or "").split()))[:200],
                        status=st_name,
                        status_category=st_cat,
                        resolution=res_name,
                        lifecycle=lifecycle,
                        issuetype=jira.field_name(f.get("issuetype")),
                        priority=jira.field_name(f.get("priority")),
                        updated=str(f.get("updated") or "")[:10],
                        matched_queries=("stdin",),
                    )
                )
            )
            if len(kept) >= 10:
                break
        entries[bid] = _result_dict(
            DupSearchResult(
                status="partial" if truncated else "complete",
                checked_at=core.now(),
                excluded_keys=tuple(own),
                truncated=truncated,
                items=tuple(kept),
            )
        )
    save_dups_v2(run_dir, entries)
    return entries


def _draft_signals_map(run, d, *, skip_linked=True):
    """Collect `{BUG-n: DefectSignals}` for unfiled CONFIRMED drafts in `run`."""
    linked = _linked_bug_hashes() if skip_linked else set()
    merged_cases = results.merged_cases(d["plan"], d["runs"])
    signals_map = {}
    for b in results.run_bugs(d["runs"]):
        bid = str(b.get("id") or "")
        draft = bug_draft.file(run, bid)
        if (
            results.first_word(b.get("classification")) != "confirmed"
            or not re.fullmatch(r"BUG-\d+", bid)
            or not draft.is_file()
            or _is_linked_in_memory(b, linked)
        ):
            continue
        failed = [c for c in merged_cases if bid in results.case_bugs(c)]
        text = bug_draft.load(draft)
        signals_map[bid] = extract_signals(
            text,
            draft=bug_draft.parse(text),
            entry=b,
            failed_cases=failed,
        )
    return signals_map


def dup_check_all(run_dir, *, as_json=False):
    """`qa-mem dup-check <run-folder> --all [--json] [--no-report]`: context-aware Jira duplicate search and selective
    enrichment for every unfiled CONFIRMED draft at once, persisting v2 records (including skipped/failed) into
    `.data/jira-dups.json`."""
    run = Path(run_dir).resolve()
    cfg, d = core.config(), results.load_run(run)
    tickets = [t["key"].strip().upper() for t in results.plan_tickets(d["plan"])]
    projects = run_projects(tickets, cfg)
    signals_map = _draft_signals_map(run, d, skip_linked=True)
    if not signals_map:
        if as_json:
            return json.dumps({"version": 2, "bugs": {}}, indent=1), False
        return "no CONFIRMED draft to check against Jira", False
    entries = search_batch(
        signals_map,
        SearchOptions(projects=projects, exclude_keys=tuple(tickets), enrich=True),
    )
    save_dups_v2(run, entries)
    if as_json:
        return json.dumps({"version": 2, "bugs": entries}, indent=1, ensure_ascii=False), True
    lines = [format_summary(bid, entries[bid]) for bid in signals_map]
    return "\n".join(lines), True


def dup_check_bug(run_dir, bug_id, searches, *, as_json=False):
    """`qa-mem dup-check <run-folder> <BUG-n> --search '<alt>' [--json]`: follow-up expansion for one draft, merged into
    `.data/jira-dups.json`."""
    run = Path(run_dir).resolve()
    bid = str(bug_id or "").strip().upper()
    if not re.fullmatch(r"BUG-\d+", bid):
        raise core.BadInput(f"dup-check: not a bug id: {bug_id!r} (expected BUG-n)")
    draft = bug_draft.file(run, bid)
    if not draft.is_file():
        raise core.BadInput(f"dup-check: no bug draft at {draft}")
    cfg, d = core.config(), results.load_run(run)
    tickets = [t["key"].strip().upper() for t in results.plan_tickets(d["plan"])]
    projects = run_projects(tickets, cfg)
    bugs = results.run_bugs(d["runs"])
    entry_bug = next((b for b in bugs if str(b.get("id") or "") == bid), None)
    failed = [c for c in results.merged_cases(d["plan"], d["runs"]) if bid in results.case_bugs(c)]
    text = bug_draft.load(draft)
    sig = extract_signals(
        text,
        draft=bug_draft.parse(text),
        entry=entry_bug,
        failed_cases=failed,
        extra_searches=searches,
    )
    existing = load_dups(run).get(bid)
    extra_only = bool(
        searches and existing and existing.get("version") == 2 and existing.get("status") in ("complete", "partial")
    )
    res = search_duplicates(
        sig,
        SearchOptions(
            projects=projects,
            exclude_keys=tuple(tickets),
            extra_searches=tuple(searches),
            enrich=True,
            extra_only=extra_only,
        ),
    )
    merged = merge_entry(existing, res)
    save_dups_v2(run, {bid: merged})
    if as_json:
        return json.dumps(merged, indent=1, ensure_ascii=False)
    return format_summary(bid, merged)


def dup_assess(run_dir, bug_id, verdict, *, match="", reason=""):
    """`qa-mem dup-check <run-folder> <BUG-n> --assess <verdict> [--match <KEY>] [--reason '<why>']`: persist assessment."""
    entry = record_assessment(run_dir, bug_id, verdict, match=match, reason=reason)
    a = entry["assessment"]
    ref = f" ({a['match']})" if a["match"] else ""
    why = f" — {a['reason']}" if a["reason"] else ""
    return f"{bug_id.upper()}: recorded {a['verdict']}{ref}{why}"


def dup_query(query, *, jira_project="", exclude=(), searches=(), enrich=True, as_json=False):
    """`qa-mem dup-check --query '<text>' [--jira-project <KEY>] [--exclude K1,K2] [--search '<alt>'] [--no-enrich]
    [--json]`: standalone read-only Stage 1 / ad-hoc Jira defect search without a run folder."""
    cfg = core.config()
    excl_keys = []
    for raw in exclude:
        for tok in re.split(r"[,\s]+", str(raw or "")):
            if not tok:
                continue
            k = tok.strip().upper()
            if not workspace.KEY_RE.fullmatch(k):
                raise core.BadInput(f"dup-check: --exclude is not a Jira key: {tok!r}")
            if k not in excl_keys:
                excl_keys.append(k)
    projects = run_projects(excl_keys, cfg, explicit=jira_project)
    sig = extract_signals(str(query or ""), extra_searches=searches)
    res = search_duplicates(
        sig,
        SearchOptions(
            projects=projects,
            exclude_keys=tuple(excl_keys),
            extra_searches=tuple(searches),
            enrich=enrich,
        ),
    )
    if as_json:
        return json.dumps(res, indent=1, ensure_ascii=False)
    return format_summary("query", res, handoff_hint=False)


def for_bug_context(
    signals: DefectSignals,
    cfg: JsonObj,
    run: JsonObj | None,
    *,
    explicit_project: str = "",
    searches: tuple[str, ...] = (),
    enabled: bool = True,
) -> JsonObj:
    """bug-context's Jira duplicate search for a draft's `run` (its tickets and cached duplicates): honors --no-dup-check (`enabled`) first, reuses valid v2 cache, else runs live
    multi-angle search + bounded enrichment via"""
    tickets = [str(k).strip().upper() for k in (run["tickets"] if run else []) if k]
    projects = run_projects(tickets, cfg, explicit_project, "bug-context")
    proj_str = ",".join(projects)
    if not enabled:
        return {
            "searched": False,
            "status": "skipped",
            "cached": False,
            "project": proj_str,
            "excluded_keys": tickets,
            "truncated": False,
            "errors": [],
            "why": "disabled",
            "queries": [],
            "items": [],
            "assessment": None,
        }
    cached = run.get("cached_duplicates") if run else None
    if not searches and projects and isinstance(cached, dict) and all(is_usable_cache(cached, p) for p in projects):
        return scrub.redact_json(
            {
                **cached,
                "searched": True,
                "cached": True,
                "why": "; ".join(cached.get("errors") or []) if cached.get("status") == "partial" else "",
            }
        )
    res = search_duplicates(
        signals,
        SearchOptions(
            projects=projects,
            exclude_keys=tuple(tickets),
            extra_searches=searches,
            enrich=True,
        ),
    )
    if (
        res["status"] == "skipped"
        and res["skip_reason"] == "no_acli"
        and isinstance(cached, dict)
        and cached.get("items")
    ):
        return scrub.redact_json(
            {
                **cached,
                "searched": False,
                "status": "partial",
                "cached": True,
                "why": "no acli (showing cached hits)",
            }
        )
    if isinstance(cached, dict) and isinstance(cached.get("assessment"), dict) and res.get("assessment") is None:
        res["assessment"] = cached["assessment"]
    st = res["status"]
    why = (
        res.get("skip_reason") or ""
        if st == "skipped"
        else "; ".join(res.get("errors") or [])
        if st in ("failed", "partial")
        else ""
    )
    return scrub.redact_json({**res, "searched": st in ("complete", "partial"), "cached": False, "why": why})
