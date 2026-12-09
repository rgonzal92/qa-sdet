"""Compact, file-SHA1-anchored trace knowledge in the memory DB (`trace_knowledge`, `trace_hints`, `trace_fts`):
validation, secret/PII scrubbing, dirty-repo guard, freshness verification, bounded retrieval (`prep`, `trace-context`,
`card`, `search`, `traces`), and lifecycle cleanup."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
from datetime import UTC, datetime

from . import codemap, core, plan_file, scrub, source_files

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Mapping, Sequence
    from typing import Any

    from .contracts import JsonObj

HINT_KINDS = ("navigation", "precondition", "behavior", "compatibility", "consumer")
CARD_HINT_KINDS = ("navigation", "precondition", "behavior", "compatibility")
CARD_MAX_LINES = 8
CARD_MAX_CHARS = 1400
MAX_ROUTES_PER_TRACE = 12
MAX_TITLE = 120
MAX_ROLE = 60
PRIOR_LIMIT = 3
PRIOR_MAX_HINTS = 6
PRIOR_MAX_CONSUMERS = 6
LIST_LIMIT = 30
VERIFIED_EVIDENCE = frozenset({"source-verified", "runtime-verified"})
CARD_HEADER = "FROM TRACE (static source hints, not requirements; confirm in the live browser):"

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SECRET_ASSIGN_RE = re.compile(
    rf"(?i)(\b(?:{scrub.SECRET_KEYS})\b\s*[:=]\s*['\"]?)"
    r"(?!\[REDACTED)(?=[A-Za-z0-9._~+-]*\d)(?=[A-Za-z0-9._~+-]*[A-Za-z])[A-Za-z0-9._~+-]{12,}(['\"]?)"
)
_LINE_SUFFIX_RE = re.compile(r":\d[\d:-]*$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_URL_AUTH_RE = re.compile(r"^([a-z][a-z0-9+.-]*://)[^/\s?#]*@", re.I)
_NOT_A_RESTATEMENT = frozenset("not no never only without except unless non t".split())

forget_repo_traces = codemap.forget_repo_traces  # cycle-free: codemap owns the SQL delete for codemap_forget


# ---------- schema presence (read-only pre-upgrade DBs) ----------
def _count(con: sqlite3.Connection, sql: str) -> int:
    try:
        return len(con.execute(sql).fetchall())
    except sqlite3.Error:
        return 0


def _has_tables(con: sqlite3.Connection) -> bool:
    sql = "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('trace_knowledge', 'trace_hints')"
    return bool(core.cached(con, "trace_tables", lambda: _count(con, sql) == 2))


def _has_fts(con: sqlite3.Connection) -> bool:
    sql = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='trace_fts'"
    return bool(core.cached(con, "trace_fts", lambda: _count(con, sql) > 0))


def _has_ingested_at(con: sqlite3.Connection) -> bool:
    def check() -> bool:
        try:
            return any(r[1] == "ingested_at" for r in con.execute("PRAGMA table_info(trace_knowledge)").fetchall())
        except sqlite3.Error:
            return False

    return bool(core.cached(con, "trace_ingested_at", check))


# ---------- scrubbing, normalization & path guards ----------
def _scrub_text(text: object, limit: int = core.MAX_TEXT) -> str:
    raw = core.as_text(text)
    if not raw.strip():
        return ""
    clean = scrub.redact_json_text(scrub.redact(raw))
    clean = _EMAIL_RE.sub("[REDACTED-EMAIL]", clean)
    clean = _SECRET_ASSIGN_RE.sub(r"\1[REDACTED]\2", clean)
    flat = " ".join(clean.split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"  # a cut is marked, never silent


def _norm_src(raw: object) -> str:
    """Relative POSIX path with trailing :line(-line) and leading ./ stripped, or '' when invalid/unsafe."""
    s = core.as_text(raw).strip()
    if not s or "\x00" in s or len(s) > 500:
        return ""
    s = _LINE_SUFFIX_RE.sub("", s).strip()
    while s.startswith("./"):
        s = s[2:]
    if not s or s.startswith(("/", "~")) or "\\" in s or os.path.isabs(s):
        return ""
    parts = [p for p in s.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return ""
    rel = "/".join(parts)
    if not (rel.isprintable() and rel.encode("utf-8", "ignore").decode() == rel):
        return ""
    return rel


def _read_anchored_bytes(real_repo: str, rel: str, roots: source_files.Roots | None = None) -> bytes | None:
    """Read regular non-symlink file inside `real_repo` up to source_files.MAX_FILE_BYTES, else None."""
    if source_files.has_symlink_component(real_repo, rel):
        return None
    cand = os.path.join(real_repo, *rel.split("/"))
    try:
        st = os.lstat(cand)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_size > source_files.MAX_FILE_BYTES:
        return None
    real_file = os.path.realpath(cand)
    if (
        real_file == real_repo
        or not source_files.under(real_file, real_repo)
        or source_files.file_forbidden(real_file, roots)
    ):
        return None
    try:
        with open(real_file, "rb") as fh:
            data = fh.read(source_files.MAX_FILE_BYTES + 1)
    except OSError:
        return None
    return None if len(data) > source_files.MAX_FILE_BYTES else data


def _resolve_repo_for_src(
    raw_repo: str, rel: str, fallbacks: Sequence[str], roots: source_files.Roots | None = None
) -> str:
    if raw_repo:
        real = os.path.realpath(os.path.expanduser(raw_repo))
        return real if os.path.isdir(real) and not source_files.repo_forbidden(real, roots) else ""
    hits = [
        fb
        for fb in fallbacks
        if not source_files.has_symlink_component(fb, rel) and os.path.isfile(os.path.join(fb, *rel.split("/")))
    ]
    return hits[0] if len(hits) == 1 else ""


def _clean_fallbacks(fallback_repos: Sequence[str], roots: source_files.Roots) -> list[str]:
    fallbacks: list[str] = []
    for r in fallback_repos:
        if not isinstance(r, str) or not r.strip():
            continue
        real = os.path.realpath(os.path.expanduser(r.strip()))
        if os.path.isdir(real) and not source_files.repo_forbidden(real, roots) and real not in fallbacks:
            fallbacks.append(real)
    return fallbacks


NOTHING_ANCHORED = "no valid source files anchored"
HOW_TO_NAME_A_FILE = 'name each file as {"repo": "<the repository\'s folder, absolute>", "src": "<its path inside it>"}'


def _out_of_a_link(path: str) -> bool:
    """Whether a `..` in an absolute path steps back out of a link: the system goes to the parent of the link's
    target there, which the path's text (normpath) does not show."""
    drive, rest = os.path.splitdrive(path)
    if os.altsep:
        rest = rest.replace(os.altsep, os.sep)
    walked: list[str] = []
    for part in rest.split(os.sep):
        if part == "..":
            if walked and os.path.islink(os.path.join(drive + os.sep, *walked)):
                return True
            walked = walked[:-1]
        elif part not in ("", "."):
            walked.append(part)
    return False


def _split_absolute(path: str, raw_repo: str, fallbacks: Sequence[str]) -> tuple[str, str]:
    """(repo, path inside it) of an absolute path: the nearest folder above it that is the repo it names, else a known
    folder, else (no repo named) its git repository. The path is cut as written, never resolved, so a link inside the
    repo is still refused where the file is read; a `..` out of a link is refused here, before normpath undoes it."""
    if _out_of_a_link(path):
        return "", ""
    norm = os.path.normpath(path)
    homes = {os.path.realpath(os.path.expanduser(raw_repo))} if raw_repo else set(fallbacks)
    above = [norm]
    while os.path.dirname(above[-1]) != above[-1]:
        above.append(os.path.dirname(above[-1]))
    real = {a: os.path.realpath(a) for a in above[1:]}
    home = next((a for a in above[1:] if real[a] in homes), "")
    if not home and not raw_repo and os.path.isdir(above[1]):
        top = (core.git(above[1], "rev-parse", "--show-toplevel") or "").strip()
        home = next((a for a in above[1:] if top and real[a] == os.path.realpath(top)), "")
    return (real[home], os.path.relpath(norm, home).replace(os.sep, "/")) if home else ("", "")


def _place(item: object, fallbacks: Sequence[str], roots: source_files.Roots) -> tuple[str, str]:
    """(repo, path inside it) of one file a trace names, ('', '') for one it can't place: `{"repo", "src"}` as
    references/feature-trace.md gives it, a bare path, and what an agent sends instead (found in a live trace, which
    lost what it had learned to it): `file` or `path` for `src`, a repo by the folder name of one known folder, an
    absolute path (_split_absolute)."""
    if isinstance(item, dict):
        raw_repo = core.as_text(item.get("repo")).strip()
        raw_src = next((item[k] for k in ("src", "file", "path") if item.get(k) is not None), None)
    elif isinstance(item, str):
        raw_repo, raw_src = "", item
    else:
        return "", ""
    if raw_repo and not os.path.isdir(os.path.expanduser(raw_repo)):
        known = [fb for fb in fallbacks if os.path.basename(fb) == raw_repo.strip("/")]
        raw_repo = known[0] if len(known) == 1 else raw_repo
    text = _LINE_SUFFIX_RE.sub("", core.as_text(raw_src).strip())
    if os.path.isabs(text) and len(text) <= 500 and "\x00" not in text:
        raw_repo, raw_src = _split_absolute(text, raw_repo, fallbacks)
    rel = _norm_src(raw_src)
    return (_resolve_repo_for_src(raw_repo, rel, fallbacks, roots), rel) if rel else ("", "")


def _anchor_files(
    raw_files: Sequence[object], fallback_repos: Sequence[str] = ()
) -> tuple[list[JsonObj], dict[str, JsonObj], str]:
    """Validate, read and SHA-1 anchor up to MAX_TRACE_FILES files on disk, rejecting secret/config/symlink/oversized
    paths and skipping dirty git repos. Returns (anchored_files, repos_meta, skip_reason)."""
    roots = source_files.forbidden_roots()
    fallbacks = _clean_fallbacks(fallback_repos, roots)

    anchored: list[JsonObj] = []
    seen: set[tuple[str, str]] = set()
    named: list[str] = []  # every repo a file names: a dirty one past the cap holds the trace too (found by audit)
    for item in raw_files:
        real_repo, rel = _place(item, fallbacks, roots)
        if not rel:
            continue
        if real_repo and real_repo not in named:
            named.append(real_repo)
        if not real_repo or (real_repo, rel) in seen or len(anchored) >= core.MAX_TRACE_FILES:
            continue
        if source_files.SECRET_FILE_RE.search(os.path.basename(rel)):
            continue
        data = _read_anchored_bytes(real_repo, rel, roots)
        if data is None:
            continue
        if source_files.CONFIG_FILE_RE.search(rel) and not source_files.shell_menu(
            rel, source_files.decode_source(data)
        ):
            continue
        seen.add((real_repo, rel))
        sha1 = hashlib.sha1(data, usedforsecurity=False).hexdigest()
        anchored.append({"repo": real_repo, "src": rel, "sha1": sha1})

    if not anchored:
        return [], {}, NOTHING_ANCHORED

    repos_meta: dict[str, JsonObj] = {}
    mine = {str(f["repo"]) for f in anchored}
    for repo in sorted(named, key=lambda r: r not in mine):  # the anchored files' repos first, as before
        root = (core.git(repo, "rev-parse", "--show-toplevel") or "").strip()
        if root:
            status = core.git(repo, "--no-optional-locks", "status", "--porcelain", "--", ".")
            if status is None:
                return [], {}, f"git status unreadable: {repo}"
            if status.strip():
                return [], {}, f"dirty repo: {repo}"
            if repo not in mine:
                continue
            branch = (core.git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
            head = (core.git(repo, "rev-parse", "--short", "HEAD") or "").strip() or None
            repos_meta[repo] = {"branch": branch, "head": head}
        elif repo in mine:
            repos_meta[repo] = {"branch": None, "head": None}
    return anchored, repos_meta, ""


def _named_repos(raw_files: Sequence[object], fallback_repos: Sequence[str] = ()) -> list[str]:
    """The repos the trace's files resolve to, read from nothing but their names: a held trace's (ingest keeps their
    HEADs, and drops the trace when one moved before its retry)."""
    roots = source_files.forbidden_roots()
    fallbacks = _clean_fallbacks(fallback_repos, roots)
    out: list[str] = []
    for item in raw_files:
        repo, rel = _place(item, fallbacks, roots)
        if rel and repo not in out:
            out.append(repo)
    return [r for r in out if r]


# ---------- payload normalization & writes ----------
def _topic_key(routes: Sequence[str], title: str) -> str:
    slug = _SLUG_RE.sub("-", title.lower()).strip("-")[:80]
    if not slug:
        slug = hashlib.sha1(title.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:8]
    return f"{routes[0].lower()}|{slug}" if routes else slug


def _norm_route_safe(raw: object) -> str:
    """Normalize a route even if scrub.redact() already turned `user:pass@` into `[REDACTED]@` (which urlsplit
    otherwise rejects as an invalid IPv6 URL), and mask any email PII segments to `:id`."""
    s = core.as_text(raw).strip()
    if not s:
        return ""
    s = _URL_AUTH_RE.sub(r"\1", s)
    return scrub.redact(_EMAIL_RE.sub(":id", core.norm_route(s)))


def _norm_routes(raw: object) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("'routes' must be a list of strings")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        r = _norm_route_safe(item)
        if r and r != "*" and r not in out:
            out.append(r)
        if len(out) >= MAX_ROUTES_PER_TRACE:
            break
    return out


def _norm_flow(raw: object) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        parts = [_scrub_text(x, core.MAX_TEXT) for x in raw if core.as_text(x).strip()]
        text = " -> ".join(p for p in parts if p)[: core.MAX_TEXT]
        return text or None
    if isinstance(raw, str):
        return _scrub_text(raw, core.MAX_TEXT) or None
    raise ValueError("'flow' must be a string or list of strings")


def _norm_consumers(raw: object) -> list[JsonObj]:
    """The affected locations (`consumers`) a trace keeps, at most core.MAX_TRACE_LOCATIONS, each with its `files` as
    given (save_trace anchors them)."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("'consumers' must be a list of objects")
    out: list[JsonObj] = []
    seen: set[tuple[str, str, str]] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        area = _scrub_text(item.get("area"), 100)
        if not area:
            continue
        route = _norm_route_safe(item.get("route")) if item.get("route") else ""
        route = "" if route == "*" else route
        layer = _scrub_text(item.get("layer"), 40)
        rel = _scrub_text(item.get("relationship"), 180)
        component = _scrub_text(item.get("component"), 100)
        key = (area.lower(), route, component.lower())
        if key in seen:
            continue
        seen.add(key)
        files = item.get("files")
        out.append(
            {
                "area": area,
                "route": route,
                "layer": layer,
                "relationship": rel,
                "component": component,
                "files": files[: core.MAX_TRACE_FILES] if isinstance(files, list) else [],
            }
        )
        if len(out) >= core.MAX_TRACE_LOCATIONS:
            break
    return out


def _location_files(raw: Sequence[object], anchored: Sequence[JsonObj]) -> list[JsonObj]:
    """A location's given files as the trace anchored them ({repo, src}, in order): a file given without its repo is
    the one anchored file of that path; one not anchored (unsafe, gone, over the trace's file cap) is left out."""
    repos_of: dict[str, list[str]] = {}
    for f in anchored:
        repos_of.setdefault(str(f["src"]), []).append(str(f["repo"]))
    out: list[JsonObj] = []
    for item in raw:
        if isinstance(item, dict):
            raw_repo = core.as_text(item.get("repo")).strip()
            rel = _norm_src(item.get("src") if item.get("src") is not None else item.get("file"))
        else:
            raw_repo, rel = "", _norm_src(item)
        repos = repos_of.get(rel, []) if rel else []
        real = os.path.realpath(os.path.expanduser(raw_repo)) if raw_repo else ""
        repo = real if real in repos else (repos[0] if not raw_repo and len(repos) == 1 else "")
        if repo and {"repo": repo, "src": rel} not in out:
            out.append({"repo": repo, "src": rel})
    return out


def _norm_hints(raw: object, *, strict: bool = True) -> list[JsonObj]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("'hints' must be a list of objects")
    out: list[JsonObj] = []
    for item in raw:
        if not isinstance(item, dict):
            if strict:
                raise ValueError("each hint must be an object")
            continue
        kind = core.as_text(item.get("kind")).strip().lower()
        if kind not in HINT_KINDS:
            if strict:
                raise ValueError(f"hint 'kind' must be one of {', '.join(HINT_KINDS)}")
            continue
        raw_page = core.as_text(item.get("page") if item.get("page") is not None else item.get("route")).strip()
        page = "*" if raw_page in ("", "*") else (_norm_route_safe(raw_page) or "*")
        text = _scrub_text(item.get("text"), core.MAX_TEXT)
        if not text:
            continue
        role = _scrub_text(item.get("role"), MAX_ROLE)
        out.append({"page": page, "kind": kind, "text": text, "role": role})
    return out


def save_trace(
    con: sqlite3.Connection,
    payload: Mapping[str, Any],
    *,
    source_kind: str = "trace",
    ts: str | None = None,
    fallback_repos: Sequence[str] = (),
) -> JsonObj:
    """Validate, scrub, disk-SHA1-anchor, upsert and cap-enforce a trace record. Raises ValueError for bad payload
    schema; returns {'stored': False, 'reason': ...} cleanly for operational skips (dirty repo, no valid files)."""
    if not isinstance(payload, dict):
        raise ValueError("trace payload must be a JSON object")
    if source_kind not in ("trace", "plan"):
        raise ValueError("source_kind must be 'trace' or 'plan'")

    clean = scrub.redact_json(payload)
    title = _scrub_text(clean.get("title"), MAX_TITLE)
    summary = _scrub_text(clean.get("summary"), core.MAX_TEXT)
    if not title:
        raise ValueError("'title' is required")
    if not summary:
        raise ValueError("'summary' is required")
    raw_files = clean.get("files")
    if not isinstance(raw_files, list):
        raise ValueError("'files' must be a list")

    routes = _norm_routes(clean.get("routes"))
    flow = _norm_flow(clean.get("flow"))
    consumers = _norm_consumers(clean.get("consumers"))
    hints = _norm_hints(clean.get("hints"), strict=(source_kind == "trace"))
    source_ref = _scrub_text(clean.get("source_ref"), 100) or None

    loc_files = [f for c in consumers for f in c["files"]]  # anchored with the trace's own: clean repos only
    # the confirmed locations' files first: past MAX_TRACE_FILES a location without its files has no freshness of
    # its own and matches no file in suggested_locations
    anchored, repos_meta, skip_reason = _anchor_files([*loc_files, *raw_files], fallback_repos)
    if skip_reason:
        fix = {"fix": HOW_TO_NAME_A_FILE} if skip_reason == NOTHING_ANCHORED else {}  # the one refusal a retry mends
        return {
            "stored": False,
            "reason": skip_reason,
            "repos": _named_repos([*loc_files, *raw_files], fallback_repos),
            **fix,
        }
    for c in consumers:
        c["files"] = _location_files(c["files"], anchored)

    stamp = ts or core.now()
    ingested_stamp = core.now()
    tkey = _topic_key(routes, title)
    touched_pages: set[tuple[str, str]] = set()
    evicted_older = 0
    with con:
        if _has_ingested_at(con):
            con.execute(
                "INSERT INTO trace_knowledge("
                "topic_key, title, summary, routes, flow, consumers, repos, files, source_kind, source_ref, ts, ingested_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(topic_key) DO UPDATE SET "
                "title=excluded.title, summary=excluded.summary, routes=excluded.routes, flow=excluded.flow, "
                "consumers=excluded.consumers, repos=excluded.repos, files=excluded.files, "
                "source_kind=excluded.source_kind, source_ref=excluded.source_ref, ts=excluded.ts, "
                "ingested_at=excluded.ingested_at",
                (
                    tkey,
                    title,
                    summary,
                    json.dumps(routes, ensure_ascii=False),
                    flow,
                    json.dumps(consumers, ensure_ascii=False),
                    json.dumps(repos_meta, ensure_ascii=False, sort_keys=True),
                    json.dumps(anchored, ensure_ascii=False),
                    source_kind,
                    source_ref,
                    stamp,
                    ingested_stamp,
                ),
            )
        else:
            con.execute(
                "INSERT INTO trace_knowledge("
                "topic_key, title, summary, routes, flow, consumers, repos, files, source_kind, source_ref, ts"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(topic_key) DO UPDATE SET "
                "title=excluded.title, summary=excluded.summary, routes=excluded.routes, flow=excluded.flow, "
                "consumers=excluded.consumers, repos=excluded.repos, files=excluded.files, "
                "source_kind=excluded.source_kind, source_ref=excluded.source_ref, ts=excluded.ts",
                (
                    tkey,
                    title,
                    summary,
                    json.dumps(routes, ensure_ascii=False),
                    flow,
                    json.dumps(consumers, ensure_ascii=False),
                    json.dumps(repos_meta, ensure_ascii=False, sort_keys=True),
                    json.dumps(anchored, ensure_ascii=False),
                    source_kind,
                    source_ref,
                    stamp,
                ),
            )
        tid = int(con.execute("SELECT id FROM trace_knowledge WHERE topic_key=?", (tkey,)).fetchone()[0])
        # Enforce MAX_TRACES app-wide before writing hints so an immediately evicted old trace neither
        # steals a newer trace's hints nor reports stored=True.
        evicted = [
            int(r[0])
            for r in con.execute(
                "SELECT id FROM trace_knowledge ORDER BY ts DESC, id DESC LIMIT -1 OFFSET ?",
                (core.MAX_TRACES,),
            ).fetchall()
        ]
        for eid in evicted:
            con.execute("DELETE FROM trace_hints WHERE trace_id=?", (eid,))
            con.execute("DELETE FROM trace_knowledge WHERE id=?", (eid,))
        if tid in evicted:
            return {"stored": False, "reason": "older than stored trace cap"}
        con.execute("DELETE FROM trace_hints WHERE trace_id=?", (tid,))
        for h in hints:
            con.execute(
                # a hint another stored trace already holds becomes this newer one's (forgetting the older trace
                # leaves it: found by audit), and a role it gave is never blanked
                "INSERT INTO trace_hints(trace_id, page, kind, text, role, ts) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(page, kind, text) DO UPDATE SET trace_id=excluded.trace_id, "
                "role=coalesce(nullif(excluded.role, ''), trace_hints.role), ts=excluded.ts",
                (tid, h["page"], h["kind"], h["text"], h["role"], stamp),
            )
            touched_pages.add((str(h["page"]), str(h["kind"])))
        # Enforce MAX_TRACE_HINTS per (trace, page, kind) (keeping first-listed hints within the same ts) and
        # MAX_PAGE_TRACE_HINTS per (page, kind) across traces
        for page, kind in touched_pages:
            if con.execute(
                "SELECT 1 FROM trace_hints WHERE trace_id=? AND page=? AND kind=? LIMIT 1 OFFSET ?",
                (tid, page, kind, core.MAX_TRACE_HINTS),
            ).fetchone():
                con.execute(
                    "DELETE FROM trace_hints WHERE trace_id=? AND page=? AND kind=? AND id NOT IN ("
                    "SELECT id FROM trace_hints WHERE trace_id=? AND page=? AND kind=? ORDER BY ts DESC, id ASC LIMIT ?)",
                    (tid, page, kind, tid, page, kind, core.MAX_TRACE_HINTS),
                )
            if con.execute(
                "SELECT 1 FROM trace_hints WHERE page=? AND kind=? LIMIT 1 OFFSET ?",
                (page, kind, core.MAX_PAGE_TRACE_HINTS),
            ).fetchone():
                cur = con.execute(
                    "DELETE FROM trace_hints WHERE page=? AND kind=? AND id NOT IN ("
                    "SELECT id FROM trace_hints WHERE page=? AND kind=? ORDER BY ts DESC, trace_id DESC, id ASC LIMIT ?)",
                    (page, kind, page, kind, core.MAX_PAGE_TRACE_HINTS),
                )
                evicted_older += max(0, cur.rowcount)
        stored_hints = int(con.execute("SELECT count(*) FROM trace_hints WHERE trace_id=?", (tid,)).fetchone()[0])
    return {
        "stored": True,
        "id": tid,
        "hints": stored_hints,
        "files": len(anchored),
        **({"evicted": evicted_older} if evicted_older else {}),
    }


def _plan_sa_repos(sa: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    raw = sa.get("repos")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                out.append(item.strip())
            elif isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
                out.append(item["path"].strip())
    return out


def _plan_files(sa: Mapping[str, Any]) -> list[object]:
    files: list[object] = []
    if isinstance(sa.get("files"), list):
        files.extend(sa["files"])
    if isinstance(sa.get("components"), list):
        for comp in sa["components"]:
            if not isinstance(comp, dict):
                continue
            if isinstance(comp.get("location"), str) and comp["location"].strip():
                files.append(comp["location"].strip())
            if isinstance(comp.get("files"), list):
                files.extend(comp["files"])
    return files


def _collect_plan_hints(
    hints: list[JsonObj],
    raw: object,
    *,
    kind: str,
    str_page: str,
    dict_page: str,
    add_route: Any,
    prefix: str = "",
) -> None:
    items = [raw] if isinstance(raw, (str, dict)) else raw if isinstance(raw, list) else []
    for item in items:
        if isinstance(item, dict):
            page = core.as_text(item.get("route") if item.get("route") is not None else item.get("page")).strip()
            if page and page != "*":
                add_route(page)
            text = core.as_text(item.get("text")).strip()
            role = core.as_text(item.get("role"))
            target_page = page or dict_page
        elif isinstance(item, str) and item.strip():
            text, role, target_page = item.strip(), "", str_page
        else:
            continue
        if not text:
            continue
        if prefix and not text.casefold().startswith(prefix.casefold()):
            text = f"{prefix}: {text}"
        hints.append({"page": target_page or "*", "kind": kind, "text": text, "role": role})


def _plan_hints_and_consumers(
    sa: Mapping[str, Any], plan: Mapping[str, Any]
) -> tuple[list[JsonObj], list[JsonObj], list[str]]:
    hints: list[JsonObj] = []
    routes: list[str] = []
    add_route = lambda r: routes.append(nr) if (nr := _norm_route_safe(r)) and nr != "*" and nr not in routes else None

    if isinstance(sa.get("routes"), list):
        for r in sa["routes"]:
            if isinstance(r, str):
                add_route(r)

    for key, kind in (
        ("navigation", "navigation"),
        ("preconditions", "precondition"),
        ("compatibility", "compatibility"),
    ):
        _collect_plan_hints(
            hints,
            sa.get(key),
            kind=kind,
            str_page=routes[0] if routes else "*",
            dict_page="*",
            add_route=add_route,
        )

    if isinstance(sa.get("components"), list):
        for comp in sa["components"]:
            if not isinstance(comp, dict):
                continue
            name = core.as_text(comp.get("component")).strip()
            comp_route = core.as_text(comp.get("route")).strip()
            if comp_route and comp_route != "*":
                add_route(comp_route)
            if isinstance(comp.get("routes"), list):
                for r in comp["routes"]:
                    if isinstance(r, str) and r.strip() and r.strip() != "*":
                        add_route(r)
                        if not comp_route:
                            comp_route = r.strip()
            comp_page = comp_route or (routes[0] if routes else "*")
            for field, kind in (
                ("mechanics", "behavior"),
                ("preconditions", "precondition"),
                ("compatibility", "compatibility"),
            ):
                _collect_plan_hints(
                    hints,
                    comp.get(field),
                    kind=kind,
                    str_page=comp_page,
                    dict_page=comp_page,
                    add_route=add_route,
                    prefix=name,
                )

    consumers: list[JsonObj] = []
    impact = plan.get("impact_map")
    if isinstance(impact, list):
        for entry in impact:
            if not isinstance(entry, dict):
                continue
            ev = core.as_text(entry.get("evidence")).strip().lower()
            if ev not in VERIFIED_EVIDENCE:
                continue
            area = plan_file.text(entry.get("area"))
            rel = plan_file.text(entry.get("relationship"))
            route = core.as_text(entry.get("route")).strip()
            layer = core.as_text(entry.get("layer")).strip()
            if not area:
                continue
            if route and route != "*":
                add_route(route)
            consumers.append(
                {
                    "area": area,
                    "route": route,
                    "layer": layer,
                    "relationship": rel,
                    "component": plan_file.text(entry.get("component")),
                    "files": entry["files"] if isinstance(entry.get("files"), list) else [],
                }
            )
            hint_text = f"{area}: {rel}" if rel else area
            hints.append(
                {"page": route or (routes[0] if routes else "*"), "kind": "consumer", "text": hint_text, "role": ""}
            )
    return hints, consumers, routes


def ingest_plan_trace(
    con: sqlite3.Connection,
    plan: Mapping[str, Any],
    ts: str,
    fallback_repos: Sequence[str] = (),
) -> JsonObj:
    """Extract reusable trace knowledge from plan.json's `source_analysis` and verified `impact_map` entries
    (ignoring ticket ACs, cases, `may_change`, `approvals`, `out_of_scope_findings`, and questions). Never raises on missing or
    partial optional fields."""
    if not isinstance(plan, dict):
        return {"stored": False, "reason": "no plan"}
    sa = plan.get("source_analysis")
    if not isinstance(sa, dict):
        return {"stored": False, "reason": "no source_analysis"}
    summary = _scrub_text(sa.get("summary"), core.MAX_TEXT)
    if not summary:
        return {"stored": False, "reason": "no source_analysis summary"}

    files = _plan_files(sa)
    hints, consumers, routes = _plan_hints_and_consumers(sa, plan)
    if not files and not any(c["files"] for c in consumers):  # the impact map's files anchor it too (found by audit)
        return {"stored": False, "reason": "no source files in source_analysis"}

    keys = [t["key"] for t in plan_file.tickets(plan)]
    first_summary = next(
        (
            t["summary"]
            for t in plan_file.entries(plan, "tickets")
            if isinstance(t.get("summary"), str) and t["summary"].strip()
        ),
        "",
    )
    title = (
        core.as_text(sa.get("title")).strip()
        or first_summary
        or core.as_text(plan.get("title")).strip()
        or summary[:MAX_TITLE]
    )
    flow_raw = sa.get("execution_flow")
    flow = flow_raw if isinstance(flow_raw, (str, list)) else None
    all_fallbacks = [*_plan_sa_repos(sa), *fallback_repos]
    payload: JsonObj = {
        "title": title,
        "summary": summary,
        "routes": routes,
        "flow": flow,
        "files": files,
        "hints": hints,
        "consumers": consumers,
        "source_ref": ", ".join(keys)[:100] if keys else "",
    }
    return save_trace(con, payload, source_kind="plan", ts=ts, fallback_repos=all_fallbacks)


# ---------- freshness: the ladder and what each reader does with it ----------
def _parse_json(raw: object, default: Any) -> Any:
    if isinstance(raw, (list, dict)):
        return raw
    if not isinstance(raw, str) or not raw:
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except ValueError:
        return default


def _parse_iso(ts: object) -> datetime | None:
    s = core.as_text(ts).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _repo_names(repos: Sequence[str]) -> dict[str, str]:
    """{repo: the name its files are labelled by} for a trace of several repos, {} for one: its folder name, and its
    whole path when another of the trace's repos has that folder name (found by the code audit: /a/web and /b/web
    gave their files one label, so a change in one made the other's locations stale)."""
    if len(repos) < 2:
        return {}
    names = [os.path.basename(r) for r in repos]
    return {r: n if names.count(n) == 1 else r for r, n in zip(repos, names, strict=True)}


def _file_label(entry: Mapping[str, Any], names: Mapping[str, str]) -> str:
    src = str(entry.get("src") or "")
    repo = str(entry.get("repo") or "")
    return f"{names.get(repo) or os.path.basename(repo)}/{src}" if names and repo else src


def _trace_repos(stored_files: Sequence[object], stored_repos: Mapping[str, Any]) -> list[str]:
    file_repos = {str(f.get("repo") or "") for f in stored_files if isinstance(f, dict) and f.get("repo")}
    return sorted((set(stored_repos) | file_repos) - {""})


def _git_dirs(path: str) -> tuple[str, str] | None:
    """(git dir, common dir) of the repo holding `path`, read from disk: a `.git` folder, or a worktree's `.git` file
    (`gitdir: …`) with its `commondir`; None outside git."""
    p = os.path.realpath(path)
    while True:
        dot = os.path.join(p, ".git")
        if os.path.isdir(dot):
            return dot, dot
        if os.path.isfile(dot):
            try:
                with open(dot, encoding="utf-8") as f:
                    line = f.read(4096).strip()
            except OSError:
                return None
            if not line.startswith("gitdir:"):
                return None
            gitdir = os.path.normpath(os.path.join(p, line[len("gitdir:") :].strip()))
            common = gitdir
            try:
                with open(os.path.join(gitdir, "commondir"), encoding="utf-8") as f:
                    common = os.path.normpath(os.path.join(gitdir, f.read(4096).strip()))
            except OSError:
                pass
            return gitdir, common
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent


def _read_ref(gitdir: str, common: str, ref: str) -> str | None:
    """The commit a ref names: its loose file (the worktree's, then the common dir's), else packed-refs."""
    for d in dict.fromkeys((gitdir, common)):
        try:
            with open(os.path.join(d, *ref.split("/")), encoding="utf-8") as f:
                sha = f.read(100).strip()
            if core.COMMIT_RE.fullmatch(sha):
                return sha
        except OSError:
            pass
    try:
        with open(os.path.join(common, "packed-refs"), encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref and core.COMMIT_RE.fullmatch(parts[0]):
                    return parts[0]
    except OSError:
        pass
    return None


def live_repo_meta(repos: Sequence[str]) -> dict[str, JsonObj]:
    """{repo: {exists, branch, head}} read from each repo's `.git` on disk, never by spawning git: what card, search
    and traces pass check_freshness so they see a branch switch or a moved HEAD as prep does. branch is 'HEAD' when
    detached (as `git rev-parse --abbrev-ref HEAD` says); a folder outside git has no branch or head."""
    out: dict[str, JsonObj] = {}
    for repo in dict.fromkeys(repos):
        if not os.path.isdir(repo):
            out[repo] = {"exists": False}
            continue
        dirs = _git_dirs(repo)
        if dirs is None:
            out[repo] = {"exists": True}
            continue
        try:
            with open(os.path.join(dirs[0], "HEAD"), encoding="utf-8") as f:
                head = f.read(4096).strip()
        except OSError:
            out[repo] = {"exists": True}
            continue
        if head.startswith("ref:"):
            ref = head[4:].strip()
            if ref == "refs/heads/.invalid":  # git reftable backend: dummy HEAD points into reftables, ask git
                branch = (core.git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "").strip() or None
                sha = (core.git(repo, "rev-parse", "HEAD") or "").strip()
                out[repo] = {
                    "exists": True,
                    "branch": branch,
                    "head": sha if core.COMMIT_RE.fullmatch(sha) else None,
                }
            else:
                out[repo] = {"exists": True, "branch": ref.removeprefix("refs/heads/"), "head": _read_ref(*dirs, ref)}
        else:
            out[repo] = {"exists": True, "branch": "HEAD", "head": head if core.COMMIT_RE.fullmatch(head) else None}
    return out


def _live_for(row: Mapping[str, Any] | sqlite3.Row) -> dict[str, JsonObj]:
    """live_repo_meta of the repos a stored trace row names."""
    return live_repo_meta(_trace_repos(_parse_json(row["files"], []), _parse_json(row["repos"], {})))


def check_freshness(
    row: Mapping[str, Any] | sqlite3.Row,
    live_repos: Mapping[str, Mapping[str, Any]] | None = None,
    now_ts: datetime | None = None,
) -> JsonObj:
    """A stored trace's freshness (freshness_of over all its files) and what it rests on: the files whose disk SHA-1
    differs, the repos gone, whether a repo is on another branch or its HEAD moved (from `live_repos`, never a git
    spawn), whether the trace is older than TRACE_TTL_DAYS."""
    stored_files = _parse_json(row["files"], [])[: core.MAX_TRACE_FILES]
    stored_repos = _parse_json(row["repos"], {})
    all_repos = _trace_repos(stored_files, stored_repos)
    names = _repo_names(all_repos)

    missing_repos: list[str] = []
    branch_mismatch = False
    head_moved = False
    for repo in all_repos:
        meta = stored_repos.get(repo) if isinstance(stored_repos.get(repo), dict) else {}
        live = (live_repos or {}).get(repo)
        exists = bool(live["exists"]) if live is not None and "exists" in live else os.path.isdir(repo)
        if not exists:
            missing_repos.append(repo)
            continue
        if live:
            s_branch, l_branch = meta.get("branch"), live.get("branch")
            if s_branch and l_branch and s_branch != l_branch:
                branch_mismatch = True
            s_head, l_head = str(meta.get("head") or ""), str(live.get("head") or "")
            if s_head and l_head and not (s_head.startswith(l_head) or l_head.startswith(s_head)):  # short vs full
                head_moved = True

    roots = source_files.forbidden_roots()
    labels: list[str] = []
    changed_files: list[str] = []
    for entry in stored_files:
        if not isinstance(entry, dict):
            continue
        repo = str(entry.get("repo") or "")
        rel = _norm_src(entry.get("src"))
        want = str(entry.get("sha1") or "")
        label = _file_label(entry, names) or str(entry.get("src") or "")
        labels.append(label)
        if not repo or not rel or not want or repo in missing_repos:
            changed_files.append(label)
            continue
        data = _read_anchored_bytes(repo, rel, roots)
        if data is None or hashlib.sha1(data, usedforsecurity=False).hexdigest() != want:
            changed_files.append(label)

    now_dt = now_ts or datetime.now(UTC)
    ts_dt = _parse_iso(row["ts"])
    age_days = max(0.0, (now_dt - ts_dt).total_seconds() / 86400.0) if ts_dt is not None else 0.0
    seen: JsonObj = {
        "changed_files": changed_files,
        "missing_repos": missing_repos,
        "branch_mismatch": branch_mismatch,
        "head_moved": head_moved,
        "expired": age_days > core.TRACE_TTL_DAYS,
        "total_files": len(labels),
    }
    return {"freshness": freshness_of(labels, seen)[0], **seen}


def freshness_of(files: Sequence[str], seen: Mapping[str, Any]) -> tuple[str, list[str]]:
    """The freshness ladder, the one place it is written, for a set of a trace's files (labels as check_freshness spells
    them): all of them, or the ones one location was confirmed from. `seen` is check_freshness's (`changed_files`,
    `missing_repos`, `expired`, `head_moved`). With it, the ones of `files` that changed. Another branch is no rung:
    READERS says what each reader does with it.
    - unverified: a repo of the trace is gone, or there is no file to check
    - stale: every file changed, or the trace is older than TRACE_TTL_DAYS and a repo's HEAD moved since
    - changed: some files changed
    - aging: none changed, and the trace is older than TRACE_TTL_DAYS
    - fresh: none changed, and the trace is newer"""
    gone = set(seen["changed_files"])
    changed = [f for f in files if f in gone]
    if seen["missing_repos"] or not files:
        return "unverified", changed
    if len(changed) == len(files) or (seen["expired"] and seen["head_moved"]):
        return "stale", changed
    return ("changed" if changed else "aging" if seen["expired"] else "fresh"), changed


# What each reader does with a trace's freshness, the one table of it: the page card hides what it cannot trust,
# search shows every hit and stars what is not fresh. Wherever a trace is shown, another branch stars it. prep and
# trace-context are not in it: they pass each freshness on, with branch_mismatch, for the coordinator to weigh
# (references/feature-trace.md).
SHOWN, STARRED, HIDDEN = "shown", "starred", "hidden"
MOSTLY_CHANGED = "changed, more than half"  # a reader's split of `changed`: over half the trace's files changed
READERS: dict[str, dict[str, str]] = {
    "card": {
        "fresh": SHOWN,
        "aging": STARRED,
        "changed": STARRED,
        MOSTLY_CHANGED: HIDDEN,
        "stale": HIDDEN,
        "unverified": HIDDEN,
    },
    "search": {
        "fresh": SHOWN,
        "aging": STARRED,
        "changed": STARRED,
        MOSTLY_CHANGED: STARRED,
        "stale": STARRED,
        "unverified": STARRED,
    },
}


def _reading(con: sqlite3.Connection, reader: str, tid: int, cache: dict[int, str]) -> str:
    """READERS's cell for `reader` and trace #tid (a trace gone reads as unverified), cached per trace."""
    if tid not in cache:
        row = con.execute("SELECT files, repos, ts FROM trace_knowledge WHERE id=?", (tid,)).fetchone()
        st = check_freshness(row, _live_for(row)) if row else None
        rung = str(st["freshness"]) if st else "unverified"
        if st and rung == "changed" and len(st["changed_files"]) * 2 > max(int(st["total_files"]), 1):
            rung = MOSTLY_CHANGED
        cell = READERS[reader][rung]
        cache[tid] = STARRED if cell == SHOWN and st and st["branch_mismatch"] else cell
    return cache[tid]


# ---------- FTS & retrieval ----------
def _fts_or_query(terms: Sequence[str]) -> str:
    tokens = list(dict.fromkeys(w.lower() for t in terms for w in re.findall(r"\w+", str(t)) if len(w) >= 2))[:12]
    return " OR ".join(f'"{t}"' for t in tokens)


def _fts_and_query(words: Sequence[str], nots: Sequence[str]) -> str:
    pos = " AND ".join(f'"{w}"' for w in words if w)
    if not pos:
        return ""
    neg = " ".join(f'NOT "{n}"' for n in nots if n)
    return f"{pos} {neg}".strip()


def prior_traces(
    con: sqlite3.Connection,
    terms: Sequence[str],
    routes: Sequence[str],
    *,
    live_repos: Mapping[str, Mapping[str, Any]] | None = None,
    limit: int = PRIOR_LIMIT,
) -> list[JsonObj]:
    """Bounded, freshness-verified prior traces for `prep` and `trace-context`. Read-only; returns [] on pre-upgrade DBs."""
    if not _has_tables(con) or limit <= 0:
        return []
    expanded: set[str] = set()
    for r in routes:
        nr = core.norm_route(r)
        if nr and nr != "*":
            expanded |= codemap.code_group(con, nr)
    stems = list(
        dict.fromkeys(t[:-1] if len(t) > 3 and t.endswith("s") else t for t in (x.lower() for x in terms) if t)
    )
    if not expanded and not stems:
        return []

    fts_ids: set[int] = set()
    if stems and _has_fts(con):
        q = _fts_or_query(terms)
        if q:
            try:
                fts_ids = {int(r[0]) for r in con.execute("SELECT rowid FROM trace_fts WHERE trace_fts MATCH ?", (q,))}
            except sqlite3.OperationalError:
                fts_ids = set()

    hinted: dict[
        int, list[tuple[str, str]]
    ] = {}  # what each trace says of a page: found by that page and its words too
    for h in con.execute("SELECT trace_id, page, text FROM trace_hints"):
        hinted.setdefault(int(h[0]), []).append((str(h[1]), str(h[2]).lower()))
    scored: list[tuple[int, str, int, sqlite3.Row, list[str]]] = []
    for row in con.execute(
        "SELECT id, topic_key, title, summary, routes, flow, consumers, repos, files, source_kind, source_ref, ts "
        "FROM trace_knowledge ORDER BY ts DESC, id DESC"
    ):
        row_routes = _parse_json(row["routes"], [])
        score = 0
        said = hinted.get(int(row["id"]), [])
        also = {p for p, _ in said} | {
            core.norm_route(c.get("route"))
            for c in _parse_json(row["consumers"], [])
            if isinstance(c, dict) and c.get("route")
        }
        if expanded and (set(row_routes) & expanded):
            score += 10
        elif expanded and (also & expanded):  # a page only its hints or consumers name
            score += 6
        if int(row["id"]) in fts_ids:
            score += 3
        main = f"{row['title']} {' '.join(row_routes)}".lower()
        body = f"{row['summary']} {row['flow'] or ''} {' '.join(text for _, text in said)}".lower()
        hit = {s for s in stems if s in main}
        score += 3 * len(hit) + sum(1 for s in stems if s not in hit and s in body)
        if score:
            scored.append((score, str(row["ts"]), int(row["id"]), row, row_routes))

    scored.sort(key=lambda t: (t[0], t[1], t[2]), reverse=True)

    out: list[JsonObj] = []
    for _, _, tid, row, row_routes in scored[:limit]:
        st = check_freshness(row, live_repos=live_repos)
        hints = con.execute(
            "SELECT page, kind, text, role FROM trace_hints WHERE trace_id=? "
            "ORDER BY CASE kind WHEN 'navigation' THEN 0 WHEN 'precondition' THEN 1 "
            "WHEN 'compatibility' THEN 2 WHEN 'behavior' THEN 3 ELSE 4 END, ts DESC LIMIT ?",
            (tid, PRIOR_MAX_HINTS),
        ).fetchall()
        consumers = [  # each with its files and freshness: suggested_locations
            {k: v for k, v in c.items() if k != "files"}
            for c in _parse_json(row["consumers"], [])[:PRIOR_MAX_CONSUMERS]
            if isinstance(c, dict)
        ]
        stored_files = _parse_json(row["files"], [])[: core.MAX_TRACE_FILES]
        names = _repo_names(_trace_repos(stored_files, _parse_json(row["repos"], {})))
        out.append(
            {
                "id": tid,
                "title": row["title"],
                "routes": row_routes,
                "traced_at": row["ts"],
                "source_kind": row["source_kind"],
                "source_ref": row["source_ref"] or "",
                "freshness": st["freshness"],
                "changed_files": st["changed_files"],
                "branch_mismatch": st["branch_mismatch"],
                "head_moved": st["head_moved"],
                "summary": row["summary"],
                "flow": row["flow"] or "",
                "hints": [
                    {
                        "page": h["page"],
                        "kind": h["kind"],
                        "text": h["text"],
                        **({"role": h["role"]} if h["role"] else {}),
                    }
                    for h in hints
                ],
                **({"hints_omitted": n} if (n := len(hinted.get(tid, [])) - len(hints)) > 0 else {}),
                "consumers": consumers,
                "files": [_file_label(f, names) for f in stored_files if isinstance(f, dict)],
            }
        )
    return out


def _path_match(a: str, b: str) -> bool:
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def suggested_locations(
    con: sqlite3.Connection,
    routes: Sequence[str],
    files: Sequence[str],
    *,
    live_repos: Mapping[str, Mapping[str, Any]] | None = None,
    limit: int = core.MAX_TRACE_LOCATIONS,
) -> tuple[list[JsonObj], int]:
    """`prep`'s `source.suggested_locations`: the affected locations earlier plans and traces confirmed, on one of
    `routes` (with its code-map group) or confirmed from a file one of `files` names (a path or its tail); file matches
    first, then newest first, one per (route, area, component), each with its own freshness (freshness_of over the
    files it was confirmed from; one with none takes its trace's) and its trace's `branch_mismatch`. At most `limit`,
    and how many more matched. Read-only. Where to look, never evidence: the coordinator re-confirms each (ADR 0014)."""
    if not _has_tables(con) or limit <= 0:
        return [], 0
    group: set[str] = set()
    for r in routes:
        nr = core.norm_route(r)
        if nr and nr != "*":
            group |= codemap.code_group(con, nr)
    wanted = [f for f in dict.fromkeys(_norm_src(x) for x in files) if f]
    if not group and not wanted:
        return [], 0
    hits: dict[str, list[tuple[sqlite3.Row, JsonObj, list[str]]]] = {"file": [], "route": []}
    seen: set[tuple[str, str, str]] = set()
    for row in con.execute(
        "SELECT id, consumers, repos, files, source_ref, ts FROM trace_knowledge ORDER BY ts DESC, id DESC"
    ):
        names = _repo_names(_trace_repos(_parse_json(row["files"], []), _parse_json(row["repos"], {})))
        for loc in _parse_json(row["consumers"], []):
            if not isinstance(loc, dict):
                continue
            loc_files = [f for f in loc.get("files") or [] if isinstance(f, dict)]
            if any(_path_match(str(f.get("src") or ""), w) for f in loc_files for w in wanted):
                matched = "file"
            elif loc.get("route") and loc["route"] in group:
                matched = "route"
            else:
                continue
            key = (
                str(loc.get("route") or ""),
                str(loc.get("area") or "").lower(),
                str(loc.get("component") or "").lower(),
            )
            if key not in seen:
                seen.add(key)
                hits[matched].append((row, {**loc, "matched": matched}, [_file_label(f, names) for f in loc_files]))
    ranked = hits["file"] + hits["route"]
    checked: dict[int, JsonObj] = {}
    out: list[JsonObj] = []
    for row, loc, labels in ranked[:limit]:
        tid = int(row["id"])
        if tid not in checked:
            checked[tid] = check_freshness(row, live_repos=live_repos)
        st = checked[tid]
        freshness, changed = freshness_of(labels, st) if labels else (str(st["freshness"]), list(st["changed_files"]))
        out.append(
            {
                "route": loc.get("route") or "",
                "area": loc.get("area") or "",
                "component": loc.get("component") or "",
                "layer": loc.get("layer") or "",
                "relationship": loc.get("relationship") or "",
                "files": labels,
                "matched": loc["matched"],
                "freshness": freshness,
                "changed_files": changed,
                "branch_mismatch": st["branch_mismatch"],
                "trace_id": tid,
                "traced_at": row["ts"],
                "source_ref": row["source_ref"] or "",
            }
        )
    return out, max(0, len(ranked) - limit)


def _is_duplicate_text(candidate: str, existing_norm: Sequence[tuple[str, set[str]]]) -> bool:
    norm = core.norm(candidate)
    if not norm:
        return True
    words = set(norm.split())
    for ex_norm, ex_words in existing_norm:
        if not ex_norm:
            continue
        if norm == ex_norm or norm in ex_norm:
            return True
        if (
            (words <= ex_words or ex_words <= words)
            and len(words & ex_words) >= 0.8 * max(len(words | ex_words), 1)
            and not any(x in _NOT_A_RESTATEMENT or any(c.isdigit() for c in x) for x in words ^ ex_words)
        ):
            return True
    return False


def card_trace_block(
    con: sqlite3.Connection,
    route: str,
    *,
    focus_words: Sequence[str] = (),
    existing_texts: Sequence[str] = (),
    ids: bool = False,
) -> list[str]:
    """Bounded `FROM TRACE` card block (`<= 8` lines, `<= 1400` chars total): `navigation`, `precondition`, `behavior`
    and `compatibility` hints, each trace's freshness read as READERS's `card` row says (hidden, or starred with ` *`)
    and deduplicated against runtime card lines. Uses `trace_hints_page` index without a temp B-tree."""
    if not _has_tables(con):
        return []
    group = sorted(codemap.code_group(con, route))
    raw_rows: list[tuple[bool, sqlite3.Row]] = []  # (is_global, row)
    for page in group:
        rows = con.execute(
            "SELECT id, trace_id, page, kind, text, role, ts FROM trace_hints WHERE page=? ORDER BY ts DESC LIMIT ?",
            (page, core.MAX_PAGE_TRACE_HINTS * len(HINT_KINDS)),
        ).fetchall()
        raw_rows.extend((False, x) for x in rows if x["kind"] in CARD_HINT_KINDS)

    focus_stems = {stem for w in focus_words if len(w) >= 3 and (stem := w.lower().rstrip("s"))}
    if focus_stems and "*" not in group:
        grows = con.execute(
            "SELECT id, trace_id, page, kind, text, role, ts FROM trace_hints WHERE page='*' ORDER BY ts DESC LIMIT ?",
            (core.MAX_PAGE_TRACE_HINTS * len(HINT_KINDS),),
        ).fetchall()
        for x in grows:
            if x["kind"] in ("precondition", "compatibility"):
                hwords = {stem for w in core.norm(x["text"]).split() if (stem := w.rstrip("s"))}
                if hwords & focus_stems:
                    raw_rows.append((True, x))
    if not raw_rows:
        return []

    # Focus matches first, then page-specific before '*', then newest ts
    def rank(item: tuple[bool, sqlite3.Row]) -> tuple[int, int, str, int]:
        is_global, x = item
        hwords = {stem for w in core.norm(x["text"]).split() if (stem := w.rstrip("s"))}
        focus_hit = bool(focus_stems and (hwords & focus_stems))
        return (0 if focus_hit else 1, 1 if is_global else 0, "", 0)

    raw_rows.sort(key=lambda it: int(it[1]["id"]))  # same ts (one trace): keep author order
    raw_rows.sort(key=lambda it: str(it[1]["ts"]), reverse=True)  # newest trace first
    raw_rows.sort(key=rank)

    existing_norm: list[tuple[str, set[str]]] = [(n, set(n.split())) for t in existing_texts if (n := core.norm(t))]
    readings: dict[int, str] = {}
    lines: list[str] = []
    used_chars = len(CARD_HEADER)

    for _, h in raw_rows:
        if len(lines) >= CARD_MAX_LINES:
            break
        tid = int(h["trace_id"])
        cell = _reading(con, "card", tid, readings)
        if cell == HIDDEN:
            continue
        text = str(h["text"])
        if _is_duplicate_text(text, existing_norm):
            continue

        tag = (
            f"{h['kind']}, role:{h['role']}"
            if h["kind"] in ("precondition", "compatibility") and h["role"]
            else str(h["kind"])
        )
        suffix = (f" (trace #{tid})" if ids else "") + (" *" if cell == STARRED else "")
        prefix = f"- [{tag}] "
        line = prefix + text + suffix
        if used_chars + 1 + len(line) > CARD_MAX_CHARS:
            if lines:
                break
            avail = CARD_MAX_CHARS - used_chars - 1 - len(prefix) - len(suffix)
            if avail < 12:
                break
            line = prefix + core.short(text, avail) + suffix
        lines.append(line)
        used_chars += 1 + len(line)
        n = core.norm(text)
        existing_norm.append((n, set(n.split())))

    return [CARD_HEADER, *lines] if lines else []


def search_traces(
    con: sqlite3.Connection,
    pos: Sequence[str],
    neg: Sequence[str],
    words: Sequence[str],
    nots: Sequence[str],
    limit: int = 5,
) -> list[str]:
    """Bounded trace search hits for `qa-mem search`: up to `limit` lines formatted `{page} [trace:{kind}] {text}`, each
    starred (` *`) as READERS's `search` row says."""
    if not _has_tables(con) or not words or limit <= 0:
        return []
    pos_low = [p.lower() for p in pos]
    neg_low = [n.lower() for n in neg]
    readings: dict[int, str] = {}
    is_stale = lambda tid: _reading(con, "search", tid, readings) == STARRED

    out: list[str] = []
    seen_tids: set[int] = set()
    for h in con.execute("SELECT trace_id, page, kind, text, role FROM trace_hints ORDER BY ts DESC, id DESC"):
        hay = f"{h['page']} {h['kind']} {h['role']} {h['text']}".lower()
        if all(p in hay for p in pos_low) and not any(n in hay for n in neg_low):
            tid = int(h["trace_id"])
            seen_tids.add(tid)
            out.append(f"{h['page']} [trace:{h['kind']}] {h['text']}" + (" *" if is_stale(tid) else ""))
            if len(out) >= limit:
                return out

    if len(out) < limit and _has_fts(con):
        q = _fts_and_query(words, nots)
        if q:
            try:
                rows = con.execute(
                    "SELECT t.id, t.title, t.summary, t.routes FROM trace_fts "
                    "JOIN trace_knowledge t ON t.id = trace_fts.rowid "
                    "WHERE trace_fts MATCH ? ORDER BY rank LIMIT ?",
                    (q, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            for r in rows:
                tid = int(r["id"])
                if tid in seen_tids:
                    continue
                routes = _parse_json(r["routes"], [])
                page = routes[0] if routes else "*"
                out.append(
                    f"{page} [trace:summary] {r['title']}: {core.short(r['summary'], 160)}"
                    + (" *" if is_stale(tid) else "")
                )
                if len(out) >= limit:
                    break
    return out


# ---------- inspection & deletion ----------
def list_traces(con: sqlite3.Connection, route: str | None = None, as_json: bool = False) -> str:
    """`qa-mem traces [route] [--json]`: stored traces with live freshness evaluation."""
    if not _has_tables(con):
        return "[]" if as_json else "no traces stored"
    group = codemap.code_group(con, core.norm_route(route)) if route and route.strip() else None
    has_ing = _has_ingested_at(con)
    sql = (
        "SELECT id, topic_key, title, summary, routes, flow, consumers, repos, files, source_kind, source_ref, ts, ingested_at "
        "FROM trace_knowledge ORDER BY ts DESC, id DESC"
        if has_ing
        else "SELECT id, topic_key, title, summary, routes, flow, consumers, repos, files, source_kind, source_ref, ts "
        "FROM trace_knowledge ORDER BY ts DESC, id DESC"
    )
    rows = con.execute(sql).fetchall()
    matched: list[tuple[sqlite3.Row, list[str], list[JsonObj], JsonObj]] = []
    for r in rows:
        routes = _parse_json(r["routes"], [])
        if group is not None:
            hint_pages = {
                x[0] for x in con.execute("SELECT DISTINCT page FROM trace_hints WHERE trace_id=?", (r["id"],))
            }
            consumer_pages = {
                core.norm_route(c.get("route"))
                for c in _parse_json(r["consumers"], [])
                if isinstance(c, dict) and c.get("route")
            }  # a page only a consumer names: prior_traces finds the trace from it too
            if not ((set(routes) | hint_pages | consumer_pages) & group):
                continue
        files = _parse_json(r["files"], [])
        st = check_freshness(r, _live_for(r))
        matched.append((r, routes, files, st))

    if as_json:
        items = []
        for r, routes, files, st in matched:
            hints = [
                {
                    "page": h["page"],
                    "kind": h["kind"],
                    "text": h["text"],
                    **({"role": h["role"]} if h["role"] else {}),
                }
                for h in con.execute(
                    "SELECT page, kind, text, role FROM trace_hints WHERE trace_id=? ORDER BY id", (r["id"],)
                )
            ]
            hint_counts: dict[str, int] = {}
            for h in hints:
                k = str(h["kind"])
                hint_counts[k] = hint_counts.get(k, 0) + 1
            ing_at = (r["ingested_at"] or "") if has_ing else ""
            items.append(
                {
                    "id": r["id"],
                    "topic_key": r["topic_key"],
                    "title": r["title"],
                    "summary": r["summary"],
                    "routes": routes,
                    "flow": r["flow"] or "",
                    "consumers": _parse_json(r["consumers"], []),
                    "repos": _parse_json(r["repos"], {}),
                    "files": files,
                    "hints": hints,
                    "hint_counts": hint_counts,
                    "source_kind": r["source_kind"],
                    "source_ref": r["source_ref"] or "",
                    "traced_at": r["ts"],
                    "ingested_at": ing_at or r["ts"],
                    "freshness": st["freshness"],
                    "changed_files": st["changed_files"],
                    "missing_repos": st["missing_repos"],
                    "branch_mismatch": st["branch_mismatch"],
                    "head_moved": st["head_moved"],
                }
            )
        return json.dumps(items, indent=1, ensure_ascii=False)

    if not matched:
        return f"no traces for {core.norm_route(route)}" if route and route.strip() else "no traces stored"
    hint_totals = {
        int(tid): int(cnt)
        for tid, cnt in con.execute("SELECT trace_id, count(*) FROM trace_hints GROUP BY trace_id").fetchall()
    }
    lines = []
    for r, routes, files, st in matched[:LIST_LIMIT]:
        ing_at = (r["ingested_at"] or "") if has_ing else ""
        ing_tag = f" (ingested {str(ing_at)[:10]})" if ing_at and str(ing_at)[:10] != str(r["ts"])[:10] else ""
        nh = hint_totals.get(int(r["id"]), 0)
        lines.append(
            f"#{r['id']} [{st['freshness']}{', other branch' if st['branch_mismatch'] else ''}] {str(r['ts'])[:10]}{ing_tag} {', '.join(routes) or '*'}  {r['title']} "
            f"({len(files)} file{'s' if len(files) != 1 else ''}, {nh} hint{'s' if nh != 1 else ''})"
        )
    if len(matched) > LIST_LIMIT:
        lines.append(f"... {len(matched) - LIST_LIMIT} older trace(s) not shown")
    return "\n".join(lines)


def invalidate_consumer(con: sqlite3.Connection, tid: int, *, location: str = "", route: str = "") -> int:
    """Drop from trace #tid's confirmed locations (`consumers`) the ones a plan found the source contradicts: those
    whose component or area is `location` (case aside), or whose route is `route`; the rest of the trace stays. How
    many were dropped (0 for an unknown trace or no match). The caller holds the transaction."""
    if not _has_tables(con) or not (location.strip() or route.strip()):
        return 0
    row = con.execute("SELECT consumers FROM trace_knowledge WHERE id=?", (tid,)).fetchone()
    if row is None:
        return 0
    name, page = location.strip().casefold(), core.norm_route(route) if route.strip() else ""
    consumers = [c for c in _parse_json(row["consumers"], []) if isinstance(c, dict)]
    hit = lambda c: bool(
        (name and name in (str(c.get("component") or "").casefold(), str(c.get("area") or "").casefold()))
        or (page and c.get("route") == page)
    )
    keep = [c for c in consumers if not hit(c)]
    if len(keep) != len(consumers):
        con.execute("UPDATE trace_knowledge SET consumers=? WHERE id=?", (json.dumps(keep, ensure_ascii=False), tid))
        _drop_location_traces(con, tid, [c for c in consumers if hit(c)], keep)
    return len(consumers) - len(keep)


def _drop_location_traces(con: sqlite3.Connection, tid: int, dropped: list[JsonObj], keep: list[JsonObj]) -> None:
    """Trace #tid's consumer hints of the `dropped` locations (`<area>: <relationship>` or the area alone, as
    _plan_hints_and_consumers writes them), and each of their routes that no kept location or hint of it still names
    (found by audit: the card and prep kept showing the contradicted place)."""
    for c in dropped:
        area = str(c.get("area") or "")
        c_route = str(c.get("route") or "")
        if c_route:
            con.execute(
                "DELETE FROM trace_hints WHERE trace_id=? AND kind='consumer' AND page=? "
                "AND (text=? OR substr(text, 1, ?)=?)",
                (tid, c_route, area, len(area) + 2, f"{area}: "),
            )
        elif kept_pages := sorted(
            {str(k.get("route") or "") for k in keep if str(k.get("area") or "") == area and k.get("route")}
        ):
            con.execute(
                f"DELETE FROM trace_hints WHERE trace_id=? AND kind='consumer' "  # noqa: S608 - placeholders only
                f"AND page NOT IN ({','.join('?' * len(kept_pages))}) AND (text=? OR substr(text, 1, ?)=?)",
                (tid, *kept_pages, area, len(area) + 2, f"{area}: "),
            )
        else:
            con.execute(
                "DELETE FROM trace_hints WHERE trace_id=? AND kind='consumer' AND (text=? OR substr(text, 1, ?)=?)",
                (tid, area, len(area) + 2, f"{area}: "),
            )
    row = con.execute("SELECT routes FROM trace_knowledge WHERE id=?", (tid,)).fetchone()
    routes = [r for r in _parse_json(row["routes"], []) if isinstance(r, str)]
    held = {c.get("route") for c in keep} | {
        r[0] for r in con.execute("SELECT page FROM trace_hints WHERE trace_id=?", (tid,)).fetchall()
    }
    gone = {c.get("route") for c in dropped} - held
    if any(r in gone for r in routes):
        con.execute(
            "UPDATE trace_knowledge SET routes=? WHERE id=?",
            (json.dumps([r for r in routes if r not in gone], ensure_ascii=False), tid),
        )


def forget_trace(con: sqlite3.Connection, tid: int) -> sqlite3.Row | None:
    """Remove trace #tid and all its trace_hints. Returns the removed row or None."""
    if not _has_tables(con):
        return None
    with con:
        row = con.execute("SELECT id, title, routes FROM trace_knowledge WHERE id=?", (tid,)).fetchone()
        if row:
            con.execute("DELETE FROM trace_hints WHERE trace_id=?", (tid,))
            con.execute("DELETE FROM trace_knowledge WHERE id=?", (tid,))
    return row


def _forget_page_traces_tx(con: sqlite3.Connection, page: str) -> int:
    if not _has_tables(con):
        return 0
    removed = con.execute("DELETE FROM trace_hints WHERE page=?", (page,)).rowcount
    for row in con.execute("SELECT id, routes FROM trace_knowledge").fetchall():
        routes = _parse_json(row["routes"], [])
        if page not in routes:
            continue
        rest = [r for r in routes if r != page]
        has_other_hints = bool(
            con.execute("SELECT 1 FROM trace_hints WHERE trace_id=? LIMIT 1", (row["id"],)).fetchone()
        )
        if not rest and not has_other_hints:
            con.execute("DELETE FROM trace_knowledge WHERE id=?", (row["id"],))
            removed += 1
        else:
            con.execute(
                "UPDATE trace_knowledge SET routes=? WHERE id=?",
                (json.dumps(rest, ensure_ascii=False), row["id"]),
            )
    return removed


def forget_page_traces(con: sqlite3.Connection, route: str) -> int:
    """Remove a retired route's trace hints and any single-route trace orphaned by it."""
    page = core.norm_route(route)
    if not page:
        return 0
    if con.in_transaction:
        return _forget_page_traces_tx(con, page)
    with con:
        return _forget_page_traces_tx(con, page)
