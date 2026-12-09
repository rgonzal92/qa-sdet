"""Context-aware Jira defect search, bounded candidate enrichment, and v2 `.data/jira-dups.json` cache.

Shared engine used by `dup-check`, `bug-context`, and `report` handoff rendering. Read-only against Jira (`acli`
`workitem search` with default fields -> selective `workitem view` enrichment + 1-hop `Duplicate` link following).
"""

from __future__ import annotations

import contextlib
import json
import re
from pathlib import Path

from . import bug_draft, core, jira, md, plan_file, results, run_folder, scrub, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Mapping, Sequence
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
SEARCH_STATUSES = ("complete", "partial", "failed", "skipped")  # a v2 entry's; a v1 one is legacy
# a check that may have missed a duplicate: Jira is checked by hand; a v1 entry (legacy) knew no state (#248)
UNFINISHED = ("partial", "failed", "skipped", "legacy")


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
class Lifecycle:
    """How the dup-check badge and the handoff word a candidate in one Jira lifecycle (jira.classify_jira_state)."""

    closed: bool  # its state is its resolution and the day it last changed, not its status
    badge: str  # the badge's word before the state: `prior closed` in `prior closed/Won't Do, 2026-11-10`
    badge_else: str  # the badge's state when Jira gave neither resolution nor status
    label: str  # what the handoff says it may be to the bug: `possible regression`
    shown: str  # the handoff's word before the state, '' for none: `resolved` in `(resolved/Fixed, 2026-11-20)`
    shown_else: str  # the handoff's state when Jira gave neither resolution nor status
    advice: str  # what the handoff says to do with it


LIFECYCLES = {  # a lifecycle Jira gives no other is resolved_other
    "open": Lifecycle(False, "open", "", "possible duplicate", "open", "", "check it before filing"),
    "resolved_fixed": Lifecycle(
        True,
        "resolved",
        "fixed",
        "possible regression",
        "resolved",
        "fixed",
        "reopen/comment or file linked regression",
    ),
    "resolved_rejected": Lifecycle(
        True,
        "prior closed",
        "rejected",
        "prior closed bug",
        "resolved",
        "rejected",
        "check prior decision before filing",
    ),
    "resolved_other": Lifecycle(
        True, "closed", "other", "closed candidate", "", "closed", "check resolution before filing"
    ),
}


def _summary(text: object) -> str:
    """A Jira summary as a candidate keeps it: one line, scrubbed, at most 200 characters."""
    return scrub.redact(" ".join(str(text or "").split()))[:200]


def _json(values: Mapping[str, Any]) -> JsonObj:
    """A record's values as JSON: a tuple is a list."""
    return {n: list(v) if isinstance(v, tuple) else v for n, v in values.items()}


@core.record
class DupCandidate:
    """One candidate Jira ticket surfaced by duplicate discovery: read from a search item (from_search) and a Jira
    view (read_view), merged with another query's hit (merged), kept in `.data/jira-dups.json` (to_dict, from_dict)
    and worded by its lifecycle (badge, handoff)."""

    key: str  # the Jira key, upper-case
    summary: str = ""  # one line, scrubbed, at most 200 characters
    status: str = ""  # Jira's status name
    status_category: str = ""  # Jira's status category key: new, indeterminate, done
    resolution: str = ""  # Jira's resolution name
    lifecycle: str = "open"  # a key of LIFECYCLES (jira.classify_jira_state)
    issuetype: str = ""  # Bug, Story, Incident, ...
    priority: str = ""  # Jira's priority name
    labels: tuple[str, ...] = ()  # from its view, scrubbed, at most 10
    components: tuple[str, ...] = ()  # from its view, scrubbed, at most 10
    updated: str = ""  # the day it last changed, YYYY-MM-DD
    description: str = ""  # from its view, as text, scrubbed, at most DESCRIPTION_CAP characters and an ellipsis
    issuelinks: tuple[JsonObj, ...] = ()  # from its view, trimmed (jira.trim_links) and scrubbed
    matched_queries: tuple[str, ...] = ()  # the queries that found it: a purpose, `stdin`, `duplicate_link:<KEY>`
    enriched: bool = False  # read from its own Jira view
    enrich_error: str = ""  # why its view failed; written only when it did

    @classmethod
    def from_search(cls, item: JsonObj, purpose: str) -> DupCandidate | None:
        """A search item's candidate, found by the query `purpose`; None for an item with no key."""
        key = str(item.get("key") or "").strip().upper()
        if not key:
            return None
        fields = f if isinstance(f := item.get("fields"), dict) else item
        lifecycle, status, category, resolution = jira.classify_jira_state(
            fields.get("status"), fields.get("resolution")
        )
        # Jira's default search omits `resolution`: a closed item without one isn't known to be Fixed until enriched
        if lifecycle == "resolved_fixed" and not resolution:
            lifecycle = "resolved_other"
        return cls(
            key=key,
            summary=_summary(fields.get("summary")),
            status=status,
            status_category=category,
            resolution=resolution,
            lifecycle=lifecycle,
            issuetype=jira.field_name(fields.get("issuetype")),
            priority=jira.field_name(fields.get("priority")),
            updated=str(fields.get("updated") or "")[:10],
            matched_queries=(purpose,),
        )

    def read_view(self, data: JsonObj) -> DupCandidate:
        """This candidate as its Jira view (`workitem view`'s answer) gives it, enriched: the view's fields, and this
        one's summary, type, priority and day where the view has none."""
        fields = f if isinstance(f := data.get("fields"), dict) else data
        lifecycle, status, category, resolution = jira.classify_jira_state(
            fields.get("status"), fields.get("resolution")
        )
        raw_desc = fields.get("description")
        desc = jira.adf_text(raw_desc) if isinstance(raw_desc, dict) else str(raw_desc or "")
        desc = scrub.redact(re.sub(r"\n{3,}", "\n\n", desc).strip())
        return DupCandidate(
            key=self.key,
            summary=_summary(fields.get("summary") or self.summary),
            status=status,
            status_category=category,
            resolution=resolution,
            lifecycle=lifecycle,
            issuetype=jira.field_name(fields.get("issuetype")) or self.issuetype,
            priority=jira.field_name(fields.get("priority")) or self.priority,
            labels=tuple(scrub.redact(str(x)) for x in (fields.get("labels") or []) if isinstance(x, str))[:10],
            components=tuple(
                scrub.redact(jira.field_name(x)) for x in (fields.get("components") or []) if jira.field_name(x)
            )[:10],
            updated=str(fields.get("updated") or self.updated)[:10],
            description=desc[:DESCRIPTION_CAP] + "…" if len(desc) > DESCRIPTION_CAP else desc,
            issuelinks=tuple(scrub.redact_json(jira.trim_links(fields.get("issuelinks")))),
            matched_queries=self.matched_queries,
            enriched=True,
        )

    def merged(self, other: DupCandidate) -> DupCandidate:
        """This candidate with another query's hit on the same ticket: each field this one lacks taken from `other`,
        its lifecycle too when this one has no status, and both hits' queries once."""
        mine, theirs = vars(self), vars(other)
        return core.replace(
            self,
            **{
                **{n: mine[n] or theirs[n] for n in mine},
                "lifecycle": self.lifecycle if self.status else other.lifecycle,
                "matched_queries": tuple(dict.fromkeys([*self.matched_queries, *other.matched_queries])),
            },
        )

    def to_dict(self) -> JsonObj:
        """The candidate as `.data/jira-dups.json` keeps it: each field, `enrich_error` only when there is one."""
        out = _json(vars(self))
        if not self.enrich_error:
            del out["enrich_error"]
        return out

    @classmethod
    def from_dict(cls, raw: Any) -> DupCandidate | None:
        """A saved candidate read back (a v2 entry's item, or a v1 list's); None for one with no key."""
        if not isinstance(raw, dict) or not raw.get("key"):
            return None
        key = str(raw["key"]).strip().upper()
        if not key:
            return None
        texts = lambda name: tuple(str(x) for x in (raw.get(name) or []) if isinstance(x, str))
        return cls(
            key=key,
            summary=_summary(raw.get("summary")),
            status=str(raw.get("status") or ""),
            status_category=str(raw.get("status_category") or ""),
            resolution=str(raw.get("resolution") or ""),
            lifecycle=str(raw.get("lifecycle") or "open"),
            issuetype=str(raw.get("issuetype") or ""),
            priority=str(raw.get("priority") or ""),
            labels=texts("labels"),
            components=texts("components"),
            updated=str(raw.get("updated") or "")[:10],
            description=str(raw.get("description") or ""),
            issuelinks=tuple(x for x in (raw.get("issuelinks") or []) if isinstance(x, dict)),
            matched_queries=texts("matched_queries"),
            enriched=bool(raw.get("enriched", False)),
            enrich_error=str(raw.get("enrich_error") or ""),
        )

    def _state(self, word: str, otherwise: str, text: Callable[[object], str] = str) -> str:
        """Its lifecycle state in words, each Jira value through `text`: `open, In Progress`, `resolved/Fixed,
        2026-11-20`; `otherwise` for a closed one with neither resolution nor status."""
        status, resolution, day = text(self.status), text(self.resolution), text(self.updated[:10])
        if not self._lifecycle().closed:
            return word + (f", {status}" if status else "")
        state = resolution or status or otherwise
        if self.lifecycle == "resolved_other" and not self.enriched and not resolution and status:
            state = f"{status}, resolution unknown"
        return (f"{word}/" if word else "") + state + (f", {day}" if day else "")

    def _lifecycle(self) -> Lifecycle:
        return LIFECYCLES.get(self.lifecycle or "open", LIFECYCLES["resolved_other"])

    def badge(self) -> str:
        """Its lifecycle in a few words, for dup-check's summary: `open, In Progress`, `Story, resolved/Fixed, 2026-11-20`."""
        lc = self._lifecycle()
        kind = f"{self.issuetype}, " if self.issuetype and self.issuetype.lower() != "bug" else ""
        return kind + self._state(lc.badge, lc.badge_else)

    def handoff(self, *, legacy: bool = False) -> str:
        """Its line in the handoff, Markdown-safe: what it may be to the bug, its state, and what to do. `legacy`: an
        entry of a v1 file, which knew no state."""
        hit = f"{md.one_line(self.key)} {md.one_line(self.summary)}"
        if legacy:
            lc = LIFECYCLES["open"]
            return f"{lc.label}: {hit} ({lc.advice})"
        lc, kind = self._lifecycle(), md.one_line(self.issuetype)
        tag = f"[{kind}] " if kind and kind.lower() != "bug" else ""
        return f"{lc.label} ({self._state(lc.shown, lc.shown_else, md.one_line)}): {tag}{hit} ({lc.advice})"


@core.record
class DupAssessment:
    """A behavioral triage verdict recorded for a bug draft (`dup-check --assess`): what record_assessment writes and
    the handoff reads."""

    verdict: str  # one of ASSESSMENT_VERDICTS
    match: str = ""  # the Jira key it matches, upper-case; '' for related_distinct with none
    reason: str = ""  # why, scrubbed, at most REASON_CAP characters
    assessed_at: str = ""  # when it was recorded (core.now)

    def to_dict(self) -> JsonObj:
        return _json(vars(self))

    @classmethod
    def from_dict(cls, raw: Any) -> DupAssessment | None:
        """A saved assessment read back; None for none."""
        if not isinstance(raw, dict):
            return None
        said = {n: str(raw.get(n) or "") for n in vars(cls(verdict=""))}  # each field, as text
        if said["verdict"] not in ASSESSMENT_VERDICTS:  # a hand-edited verdict is none (found by audit)
            return None
        # a match is a Jira key or none (found by the code audit: a hand-edited one reached the handoff's commands)
        if not workspace.KEY_RE.fullmatch(said["match"].strip().upper()):
            said["match"] = ""
        return cls(**said)


@core.record
class DupSearchResult:
    """One defect's duplicate check: the cache entry `.data/jira-dups.json` keeps under the bug's id."""

    status: str  # complete, partial, failed or skipped; legacy for a v1 entry
    checked_at: str = ""  # when it searched (core.now)
    project: str = ""  # the Jira projects it searched, comma-separated
    excluded_keys: tuple[str, ...] = ()  # the plan's own tickets, never a candidate
    truncated: bool = False  # a search had more hits than it read
    errors: tuple[str, ...] = ()  # the searches' and the views' errors, scrubbed
    skip_reason: str = ""  # why it did not search: no_acli, no_project, no_terms, disabled
    queries: tuple[JsonObj, ...] = ()  # each query run: purpose, jql, count, limit, truncated, error
    items: tuple[DupCandidate, ...] = ()  # its candidates, enriched first, at most MAX_CANDIDATES
    assessment: DupAssessment | None = None  # the verdict recorded for the bug, if any
    version: int = 2  # its file format; 1 for an entry of a v1 file, which keeps that number when saved again

    def to_dict(self) -> JsonObj:
        """The entry as `.data/jira-dups.json` keeps it: its version first, then each field."""
        rest = {n: v for n, v in vars(self).items() if n != "version"}
        return {
            "version": self.version,
            **_json(rest),
            "items": [c.to_dict() for c in self.items],
            "assessment": self.assessment.to_dict() if self.assessment else None,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> DupSearchResult:
        """A saved entry read back: a v2 one, or a v1 list of hits (`[{key, summary}]`); anything else is an empty v1
        one."""
        if isinstance(raw, list):
            return cls(status="legacy", items=_candidates(raw), version=1)
        if not (isinstance(raw, dict) and ("status" in raw or "items" in raw)):
            return cls(status="legacy", version=1)
        version = 1 if raw.get("version") == 1 or raw.get("status") == "legacy" else 2
        texts = lambda name: tuple(str(x) for x in (raw.get(name) or []) if isinstance(x, str))
        status = str(raw.get("status") or ("legacy" if version == 1 else "complete"))
        if version == 2 and status not in SEARCH_STATUSES:  # a status no search wrote: no search to trust
            status = "failed"
        return cls(
            status=status,
            checked_at=str(raw.get("checked_at") or ""),
            project=str(raw.get("project") or ""),
            excluded_keys=texts("excluded_keys"),
            truncated=bool(raw.get("truncated", False)),
            errors=texts("errors"),
            skip_reason=str(raw.get("skip_reason") or ""),
            queries=tuple(q for q in (raw.get("queries") or []) if isinstance(q, dict)),
            items=_candidates(raw.get("items") or []),
            assessment=DupAssessment.from_dict(raw.get("assessment")),
            version=version,
        )

    def merged(self, addition: DupSearchResult) -> DupSearchResult:
        """This entry with a follow-up search's `addition` (dup-check --search): both searches' hits (of one ticket
        found by both, the enriched one, with both its queries), queries and errors. An entry with no search to keep
        (v1, failed or skipped) is replaced by `addition`, keeping its assessment."""
        if self.version != 2 or self.status in ("failed", "skipped"):
            return core.replace(addition, assessment=carried(self, addition))
        by_key: dict[str, DupCandidate] = {}
        for hit in [*self.items, *addition.items]:
            prev = by_key.get(hit.key)
            if prev is None:
                by_key[hit.key] = hit
                continue
            winner = hit if hit.enriched and not prev.enriched else prev
            both = tuple(dict.fromkeys([*prev.matched_queries, *hit.matched_queries]))
            by_key[hit.key] = core.replace(winner, matched_queries=both)
        queries = (*self.queries, *addition.queries)
        skipped = (
            [f"follow-up search skipped ({addition.skip_reason})"]
            if addition.status == "skipped" and addition.skip_reason
            else []
        )
        errors = tuple(dict.fromkeys([*self.errors, *addition.errors, *skipped]))
        all_items = tuple([c for c in by_key.values() if c.enriched] + [c for c in by_key.values() if not c.enriched])
        truncated = self.truncated or addition.truncated or len(all_items) > MAX_CANDIDATES
        items = all_items[:MAX_CANDIDATES]
        if not any(not q.get("error") for q in queries):
            status = "failed"
        elif errors or truncated or any(c.enrich_error for c in items):
            status = "partial"
        else:
            status = "complete"
        return DupSearchResult(
            status=status,
            checked_at=addition.checked_at or self.checked_at or core.now(),
            project=addition.project or self.project,
            excluded_keys=tuple(dict.fromkeys([*self.excluded_keys, *addition.excluded_keys])),
            truncated=truncated,
            errors=errors,
            queries=queries,
            items=items,
            assessment=carried(self, core.replace(addition, items=all_items)),
        )

    def unfinished(self) -> bool:
        """Whether this check may have missed a duplicate (UNFINISHED, or a search cut short): Jira is checked by hand
        before the bug is filed (bug_standing.Bug.unfinished)."""
        return self.status in UNFINISHED or self.truncated

    def usable_for(self, project: str) -> bool:
        """Whether bug-context may show this entry instead of searching `project`: a v2 search that completed (or
        partly) over that project, with enriched hits or none."""
        if self.version != 2 or self.status not in ("complete", "partial"):
            return False
        want = str(project or "").strip().upper()
        if want and want not in {p.strip().upper() for p in self.project.split(",") if p.strip()}:
            return False
        return not self.items or any(c.enriched for c in self.items)


def _candidates(raw: Sequence[Any]) -> tuple[DupCandidate, ...]:
    return tuple(c for x in raw if (c := DupCandidate.from_dict(x)) is not None)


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
        norm = core.norm_route(raw)
        for seg in re.split(r"[/#!]+", norm):
            if not seg or seg == ":id" or seg.lower() == core.SECTION_SEGMENT:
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
def _send_search(acli: str, jql: str, limit: int) -> tuple[Any, str | None]:
    """One read-only `acli jira workitem search` with default fields (never rejected updated/resolution): its JSON and
    error, as jira.acli_json gives them."""
    return jira.acli_json(
        acli, ["jira", "workitem", "search", "--jql", jql, "--limit", str(limit), "--json"], timeout=60
    )


def _read_search(
    query: SearchQuery, answer: tuple[Any, str | None], exclude_set: set[str]
) -> tuple[JsonObj, list[DupCandidate], str]:
    """A query's record, hits and error kind, read from its search's `answer` (_send_search)."""
    data, err = answer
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
        cand = DupCandidate.from_search(raw, query.purpose)
        if cand is not None and workspace.KEY_RE.fullmatch(cand.key) and cand.key not in exclude_set:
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


def _add_found(cands: dict[str, DupCandidate], found: Sequence[DupCandidate]) -> None:
    """A query's hits added to `cands`, by key: a ticket another query found too is merged with its earlier hit."""
    for c in found:
        cands[c.key] = prior.merged(c) if (prior := cands.get(c.key)) else c


def _rank_key(
    cand: DupCandidate, signal_tokens: set[str], title_tokens: set[str], title: str = ""
) -> tuple[int, int, int, int, int, str]:
    """A candidate's place, best first: its summary the draft's title (`title`, core.norm'd), its summary's overlap with
    the title's terms, then how many queries found it, its overlap with every signal, a defect type before others.
    Ranked by the queries first, an exact-title duplicate fell below loose matches, was not viewed, and was cut (#180):
    first, it is always viewed and never cut to MAX_CANDIDATES."""
    sum_dom, sum_fill = _tokenize_ranked(cand.summary)
    words = set(sum_dom + sum_fill)
    exact = bool(title) and core.norm(cand.summary) == title
    kind = cand.issuetype.strip().lower()
    type_pref = 2 if (not kind or kind in DEFECT_TYPES) else (0 if kind in NON_DEFECT_TYPES else 1)
    return (
        -exact,
        -len(title_tokens & words),
        -len(cand.matched_queries),
        -len(signal_tokens & words),
        -type_pref,
        cand.key,
    )


def _select_shortlist(cands: Mapping[str, DupCandidate], signals: DefectSignals) -> tuple[list[str], list[str]]:
    """Return (shortlisted_keys_to_enrich, all_ranked_keys) with balanced open/resolved slot reservation."""
    sig_tokens = set(
        signals.title_terms
        + signals.area_terms
        + signals.symptom_terms
        + tuple(e.lower() for e in signals.error_signatures)
    )
    title_tokens, title = set(signals.title_terms), core.norm(signals.title)
    ranked = sorted(cands.values(), key=lambda c: _rank_key(c, sig_tokens, title_tokens, title))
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
    """`cand` (key `key`, None when no search found it) after its `workitem view`: read from the view, or kept with
    why the view failed; `tag`, a query to add to its matched ones (a duplicate link followed to it)."""
    base = cand or DupCandidate(key=key)
    matched = tuple(dict.fromkeys([*base.matched_queries, *([tag] if tag else [])]))
    if err or not isinstance(data, dict):
        why = scrub.redact(err or "failed to view work item")
        return core.replace(base, matched_queries=matched, enriched=False, enrich_error=why)
    return core.replace(base.read_view(data), matched_queries=matched)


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


def _skipped_result(reason: str, projects: tuple[str, ...], excludes: tuple[str, ...]) -> DupSearchResult:
    return DupSearchResult(
        status="skipped",
        checked_at=core.now(),
        project=",".join(projects),
        excluded_keys=excludes,
        skip_reason=reason,
    )


def _failed_auth_result(
    auth_err: str, projects: tuple[str, ...], excludes: tuple[str, ...], queries: list[JsonObj]
) -> DupSearchResult:
    msg = f"Jira authentication failed ({scrub.redact(auth_err)}): run `acli jira auth login`"
    return DupSearchResult(
        status="failed",
        checked_at=core.now(),
        project=",".join(projects),
        excluded_keys=excludes,
        errors=(msg,),
        queries=tuple(queries),
    )


def _finalize_draft(
    projects: tuple[str, ...],
    excludes: tuple[str, ...],
    q_recs: list[JsonObj],
    cands: dict[str, DupCandidate],
    ordered_keys: list[str],
    linked_keys: list[str],
) -> DupSearchResult:
    errors = [q["error"] for q in q_recs if q.get("error")]
    succeeded = sum(1 for q in q_recs if not q.get("error"))
    truncated = any(bool(q.get("truncated")) for q in q_recs)
    final_keys: list[str] = []
    for k in [*ordered_keys, *linked_keys]:
        if k in cands and k not in final_keys:
            final_keys.append(k)
    enriched_first = [k for k in final_keys if cands[k].enriched] + [k for k in final_keys if not cands[k].enriched]
    truncated = truncated or len(enriched_first) > MAX_CANDIDATES
    kept = [cands[k] for k in enriched_first[:MAX_CANDIDATES]]
    enrich_errs = [f"view {c.key}: {c.enrich_error}" for c in kept if c.enrich_error]
    all_errors = tuple(dict.fromkeys([*errors, *enrich_errs]))
    if succeeded == 0:
        status = "failed"
    elif errors or truncated or enrich_errs:
        status = "partial"
    else:
        status = "complete"
    return DupSearchResult(
        status=status,
        checked_at=core.now(),
        project=",".join(projects),
        excluded_keys=excludes,
        truncated=truncated,
        errors=all_errors,
        queries=tuple(q_recs),
        items=tuple(kept),
    )


def search_batch(signals_by_id: Mapping[str, DefectSignals], options: SearchOptions) -> dict[str, DupSearchResult]:
    """Run context-aware Jira duplicate discovery & enrichment across a batch of defects using one bounded pool
    (max_workers=6), each search (by JQL and limit) and each `workitem view` sent once across the drafts."""
    from concurrent.futures import Future, ThreadPoolExecutor

    projects = _clean_projects(options.projects)
    excludes = _clean_excludes(options.exclude_keys)
    exclude_set = set(excludes)
    acli = options.acli or jira.acli_path() or ""
    out: dict[str, DupSearchResult] = {}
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
            sig = core.replace(sig, extra_terms=tuple(dict.fromkeys([*sig.extra_terms, *opt_extra])))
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

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        # each search sent once a batch, by its JQL and limit: drafts on one page share their context query (#219)
        sent: dict[tuple[str, int], Future[tuple[Any, str | None]]] = {}

        def run(pairs: list[tuple[str, SearchQuery]]) -> str:
            """Each draft's queries `pairs` ([(bid, query)]) searched and read into its records and hits; the text of
            an authentication error, '' for none."""
            for _, q in pairs:
                if (q.jql, q.limit) not in sent:
                    sent[(q.jql, q.limit)] = pool.submit(_send_search, acli, q.jql, q.limit)
            auth = ""
            for bid, q in pairs:
                rec, found, kind = _read_search(q, sent[(q.jql, q.limit)].result(), exclude_set)
                q_recs[bid].append(rec)
                if kind:
                    q_err_kinds[bid].append(kind)
                    auth = auth or (rec["error"] if kind == "auth" else "")
                _add_found(cands[bid], found)
            return auth

        def fallback(bid: str) -> SearchQuery | None:
            """Draft `bid`'s untyped fallback (Q4) when a query error occurred OR unique open hits < 3."""
            open_hits = sum(1 for c in cands[bid].values() if c.lifecycle == "open")
            if "query" in q_err_kinds[bid] or open_hits < MIN_OPEN_BEFORE_FALLBACK:
                return build_fallback_query(effective_sigs[bid], projects, excludes, extra_only=options.extra_only)
            return None

        failed = lambda err: {
            **out,
            **{bid: _failed_auth_result(err, projects, excludes, q_recs[bid]) for bid in planned},
        }
        # Wave 1: Primary discovery queries (Q1, Q2, Q3, Q5) across all active drafts
        if auth_err := run([(bid, q) for bid, qs in planned.items() for q in qs]):
            return failed(auth_err)
        # Wave 1b: Conditional untyped fallback (Q4)
        if auth_err := run([(bid, fb) for bid in planned if (fb := fallback(bid)) is not None]):
            return failed(auth_err)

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


def search_duplicates(signals: DefectSignals, options: SearchOptions) -> DupSearchResult:
    """Run context-aware Jira duplicate discovery & enrichment for a single defect."""
    return search_batch({"_single": signals}, options)["_single"]


# ---------- v2 persistence, v1 compatibility & assessments ----------
def load_dups(run_dir: str | Path) -> dict[str, DupSearchResult]:
    """Read `<run-folder>/.data/jira-dups.json` (v2 or legacy v1) into `{BUG-n: entry}`."""
    raw, _ = run_folder.read(run_folder.jira_dups(run_dir))
    if not isinstance(raw, dict):
        return {}
    if raw.get("version") == 2:
        bugs = raw.get("bugs")
        if not isinstance(bugs, dict):
            return {}
        return {str(bid): DupSearchResult.from_dict(val) for bid, val in bugs.items() if isinstance(bid, str)}
    return {str(bid): DupSearchResult.from_dict(val) for bid, val in raw.items() if isinstance(bid, str)}


def carried(old: DupSearchResult | None, new: DupSearchResult) -> DupAssessment | None:
    """The verdict a search `new` of a bug keeps: its own, else `old`'s; a `related_distinct` one only while `new`
    found no candidate `old` had not (it judged those alone: found by audit, a wider search's new match was hidden)."""
    if new.assessment or old is None or old.assessment is None:
        return new.assessment
    unseen = {c.key for c in new.items} - {c.key for c in old.items}
    return None if old.assessment.verdict == "related_distinct" and unseen else old.assessment


def save_dups_v2(run_dir: str | Path, entries: Mapping[str, DupSearchResult]) -> JsonObj:
    """Persist v2 duplicate records into `<run-folder>/.data/jira-dups.json`, preserving unrelated bug entries and, for
    a draft searched again, the verdict recorded for it (found by the code audit: `--all` dropped it, and a confirmed
    duplicate's comment command turned back into a filing command). Read and written under `.data`'s own lock: two
    verdicts recorded at once both stay."""
    data = run_folder.data(run_dir)
    with workspace.qa_out_lock(data) if data.is_dir() else contextlib.nullcontext():  # a flock on the folder itself
        kept = load_dups(run_dir)
        for bid, entry in entries.items():
            old = kept.get(str(bid))
            kept[str(bid)] = core.replace(entry, assessment=carried(old, entry)) if old else entry
        doc: JsonObj = {"version": 2, "bugs": {bid: entry.to_dict() for bid, entry in kept.items()}}
        core.write(run_folder.jira_dups(run_dir), json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return doc


def record_assessment(
    run_dir: str | Path, bug_id: str, verdict: str, match: str = "", reason: str = ""
) -> DupAssessment:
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
    # a verdict judges a search's candidates (found by audit: one recorded with no search read as a complete one)
    if existing is None:
        raise core.BadInput(f"dup-check: {bid} has no duplicate search to judge: run `qa-mem dup-check` on it first")
    if v == "related_distinct" and existing.unfinished():
        why = "it was cut short" if existing.truncated else f"it is {existing.status}"
        raise core.BadInput(
            f"dup-check: --assess related_distinct needs a finished search of {bid}, and {why}: search again, or "
            "check Jira by hand"
        )
    # the entry keeps its status: a v1 one stays legacy, so the next search runs in full (#248)
    assessed = DupAssessment(verdict=v, match=m, reason=clean_reason, assessed_at=core.now())
    save_dups_v2(run_dir, {bid: core.replace(existing, assessment=assessed)})
    return assessed


# ---------- human-readable summary ----------
def format_summary(label: str, entry: DupSearchResult, *, handoff_hint: bool = True) -> str:
    """Format one duplicate-check result for concise CLI output."""
    st = entry.status or "complete"
    if st == "skipped":
        why = entry.skip_reason or "skipped"
        detail = {
            "no_acli": "acli is not installed",
            "no_project": "no Jira project key (plan ticket or jiraProject in config)",
            "no_terms": "no searchable terms in draft",
            "disabled": "disabled (--no-dup-check)",
        }.get(why, why)
        return f"{label}: not checked against Jira ({detail})"
    if st == "failed":
        why = "; ".join(entry.errors) or "search failed"
        return f"{label}: duplicate check failed ({why})"
    note = ""
    if st == "partial":
        reasons = []
        if entry.truncated:
            reasons.append("truncated")
        if entry.errors:
            reasons.append("; ".join(entry.errors[:2]))
        note = f" [partial: {', '.join(reasons) or 'incomplete'}]"
    tail = "; qa-mem report --handoff shows them above its filing command" if handoff_hint else ""
    lines = [f"{label}: {len(entry.items)} possible duplicate(s) saved ({st}){note}{tail}"]
    for it in entry.items:
        lines.append(f"  [{it.badge()}] {it.key} {it.summary}".rstrip())
    return "\n".join(lines)


# ---------- the dup-check commands and bug-context's search ----------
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
    plan = plan_file.load(run_dir)
    own = sorted({plan_file.key(t) for t in plan_file.tickets(plan)})
    own_set = set(own)
    entries = {}
    for bid, data in found.items():
        soft_err = jira.search_error(data)
        if soft_err:
            entries[bid] = DupSearchResult(
                status="failed", checked_at=core.now(), excluded_keys=tuple(own), errors=(scrub.redact(soft_err),)
            )
            continue
        raw_items = jira.items(data)
        truncated = jira.search_truncated(data, len(raw_items), 0)
        kept = []
        for x in raw_items:
            hit = DupCandidate.from_search(x, "stdin") if isinstance(x, dict) else None
            if hit is None or hit.key in own_set:
                continue
            if len(kept) >= 10:
                truncated = True
                break
            kept.append(hit)
        entries[bid] = DupSearchResult(
            status="partial" if truncated else "complete",
            checked_at=core.now(),
            excluded_keys=tuple(own),
            truncated=truncated,
            items=tuple(kept),
        )
    save_dups_v2(run_dir, entries)
    return entries


def _draft_signals(run, d):
    """`{BUG-n: DefectSignals}` of the drafts dup-check searches Jira for (bug_standing.unfiled: each CONFIRMED draft
    not filed here and not in Jira) in `run` (`d`, its load_run), each with the merged cases that name it."""
    from . import bug_standing  # below this module in the map: it imports this one

    signals_map = {}
    for bug in bug_standing.unfiled(bug_standing.read(run, d, load_dups(run))):
        if bug.draft is None:  # an unfiled Bug has its draft: said for the type checker
            continue
        text = bug_draft.load(bug.draft)
        signals_map[bug.entry["id"]] = extract_signals(
            text,
            draft=bug_draft.parse(text),
            entry=bug.entry,
            failed_cases=bug.cases,
        )
    return signals_map


def dup_check_all(run_dir, *, as_json=False):
    """`qa-mem dup-check <run-folder> --all [--json] [--no-report]`: context-aware Jira duplicate search and selective
    enrichment for every unfiled CONFIRMED draft at once, persisting v2 records (including skipped/failed) into
    `.data/jira-dups.json`."""
    run = Path(run_dir).resolve()
    cfg, d = core.config(), results.load_run(run)
    tickets = [plan_file.key(t) for t in plan_file.tickets(d.plan)]
    projects = run_projects(tickets, cfg)
    signals_map = _draft_signals(run, d)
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
        doc = {"version": 2, "bugs": {bid: e.to_dict() for bid, e in entries.items()}}
        return json.dumps(doc, indent=1, ensure_ascii=False), True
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
    tickets = [plan_file.key(t) for t in plan_file.tickets(d.plan)]
    projects = run_projects(tickets, cfg)
    folder = results.folder_results(run, d, judged=False)  # the bug its sightings make, and the merged cases
    entry_bug = next((b for b in folder.bugs if b["id"] == bid), None)
    failed = results.bug_cases(entry_bug or {"id": bid}, folder.cases)
    text = bug_draft.load(draft)
    sig = extract_signals(
        text,
        draft=bug_draft.parse(text),
        entry=entry_bug,
        failed_cases=failed,
        extra_searches=searches,
    )
    existing = load_dups(run).get(bid)
    extra_only = bool(searches and existing and existing.version == 2 and existing.status in ("complete", "partial"))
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
    merged = existing.merged(res) if existing else res
    save_dups_v2(run, {bid: merged})
    if as_json:
        return json.dumps(merged.to_dict(), indent=1, ensure_ascii=False)
    return format_summary(bid, merged)


def dup_assess(run_dir, bug_id, verdict, *, match="", reason=""):
    """`qa-mem dup-check <run-folder> <BUG-n> --assess <verdict> [--match <KEY>] [--reason '<why>']`: persist assessment."""
    a = record_assessment(run_dir, bug_id, verdict, match=match, reason=reason)
    ref = f" ({a.match})" if a.match else ""
    why = f" — {a.reason}" if a.reason else ""
    return f"{bug_id.upper()}: recorded {a.verdict}{ref}{why}"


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
        return json.dumps(res.to_dict(), indent=1, ensure_ascii=False)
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
    entry = DupSearchResult.from_dict(cached) if isinstance(cached, dict) else None
    if not searches and projects and isinstance(cached, dict) and entry and all(map(entry.usable_for, projects)):
        return scrub.redact_json(
            {
                **cached,
                "searched": True,
                "cached": True,
                "why": "; ".join(cached.get("errors") or []) if cached.get("status") == "partial" else "",
            }
        )
    found = search_duplicates(
        signals,
        SearchOptions(
            projects=projects,
            exclude_keys=tuple(tickets),
            extra_searches=searches,
            enrich=True,
        ),
    )
    if (
        found.status == "skipped"
        and found.skip_reason == "no_acli"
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
    res = found.to_dict()
    if isinstance(cached, dict) and entry is not None and (kept := carried(entry, found)) is not None:
        res["assessment"] = kept.to_dict()
    st = found.status
    why = found.skip_reason if st == "skipped" else "; ".join(found.errors) if st in ("failed", "partial") else ""
    return scrub.redact_json({**res, "searched": st in ("complete", "partial"), "cached": False, "why": why})
