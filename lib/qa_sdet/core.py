"""Config, the DB connection and schema, constants, and helpers the other modules share."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true); importing typing costs every call ~5 ms
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Mapping
    from dataclasses import dataclass as record
    from typing import Any

    from .contracts import JsonObj
else:

    def record(cls):
        """What `dataclasses.dataclass` is to the type checker, without its import (6 ms on every call): the class's
        annotations name its fields, and it gets an __init__ that takes each of them, by position or by name. A class
        value is the field's default. Fields only: no comparison, no repr, no field(), no inheritance."""
        names = tuple(cls.__annotations__)
        defaults = {n: getattr(cls, n) for n in names if hasattr(cls, n)}
        if any(isinstance(v, (list, dict, set)) for v in defaults.values()):
            raise ValueError(f"{cls.__name__}: a list, dict or set default would be shared by every record")
        if any(a in defaults and b not in defaults for a, b in itertools.pairwise(names)):
            raise TypeError(f"{cls.__name__}: a field without a default follows one with a default")

        def __init__(self, *args, **fields):
            given = dict(zip(names, args, strict=False))  # fewer args than fields: the rest by name
            if len(args) > len(names) or given.keys() & fields.keys() or fields.keys() - set(names):
                raise TypeError(f"{cls.__name__} takes {', '.join(names)}")
            given.update(fields)
            missing = [n for n in names if n not in given and n not in defaults]
            if missing:
                raise TypeError(f"{cls.__name__} needs {', '.join(missing)}")
            vars(self).update({**defaults, **given})

        cls.__init__ = __init__
        return cls


CONFIG = Path(os.environ.get("QA_SDET_CONFIG") or "~/.config/qa-sdet/config.json").expanduser()
DATA_DIR = Path(os.environ.get("QA_SDET_DATA") or "~/.local/share/qa-sdet").expanduser()
MAX_TEXT = 300
MAX_FACTS, MAX_COVERAGE, MAX_RUNS = 100, 400, 2000  # per page, per page, total
MAX_LOCATORS = 200  # confirmed locators kept per page: a crawl confirms every mapped one (about 90 on a busy page)
MAX_TRACES, MAX_TRACE_HINTS, MAX_TRACE_FILES, TRACE_TTL_DAYS = (
    100,
    30,
    30,
    30,
)  # total traces, per page, per trace, days
UNKNOWN = "unknown"
# a link or in-page state that ends the session or destroys data: never followed, opened or listed (the in-page
# harvester of session.HARVESTER_JS has the same pattern)
SKIP_LINK_RE = re.compile(r"log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove", re.I)
STATUSES = {"OPEN", "FILED", "FIXED", "INVALID", "REGRESSED"}
BROWSERS = ("chrome", "msedge", "firefox", "webkit")  # playwright-cli --browser values
VISIBLE = ("OPEN", "FILED", "REGRESSED")  # bugs the explorer must know about
# Must match the IDs in references/heuristics.md.
HEURISTICS = [
    "happy-path",
    "boundary",
    "empty-null",
    "invalid-format",
    "unicode-whitespace",
    "duplicate",
    "sequence-repeat",
    "back-refresh",
    "sort-filter-paginate",
    "error-handling",
    "loading-empty-states",
    "keyboard-a11y",
    "console-errors",
    "network-failures",
    "permissions",
]

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS pages(route TEXT PRIMARY KEY, name TEXT, build TEXT, last_verified TEXT, explored TEXT);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, page TEXT NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, source TEXT, build TEXT, ts TEXT, stale INTEGER DEFAULT 0, pinned INTEGER DEFAULT 0,
  UNIQUE(page, kind, text));
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(text, content='facts', content_rowid='id',
  tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
  INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
CREATE TABLE IF NOT EXISTS locators(page TEXT, name TEXT, locator TEXT, build TEXT,
  last_verified TEXT, stale INTEGER DEFAULT 0, top INTEGER DEFAULT 0, PRIMARY KEY(page, name));
CREATE INDEX IF NOT EXISTS locators_framed ON locators(stale, last_verified DESC)
  WHERE instr(locator, '.contentFrame().') > 0;
CREATE TABLE IF NOT EXISTS coverage(page TEXT, target TEXT, heuristic TEXT, result TEXT, build TEXT,
  run_id TEXT, ts TEXT, PRIMARY KEY(page, target, heuristic, build));
CREATE INDEX IF NOT EXISTS coverage_page ON coverage(page, build);
CREATE TABLE IF NOT EXISTS bugs(hash TEXT PRIMARY KEY, page TEXT, title TEXT, severity TEXT,
  classification TEXT, status TEXT DEFAULT 'OPEN', draft_path TEXT, first_seen TEXT, last_seen TEXT,
  seen_count INTEGER DEFAULT 1, last_run TEXT, symptom TEXT, jira_key TEXT, fixed_ts TEXT, heuristic TEXT, endpoint TEXT,
  pattern TEXT, ticket TEXT, first_build TEXT, last_build TEXT, fixed_build TEXT, regressed_count INTEGER DEFAULT 0,
  regressed_by TEXT, filed_runs TEXT);
CREATE INDEX IF NOT EXISTS bugs_page ON bugs(page, status);
CREATE INDEX IF NOT EXISTS bugs_status_seen ON bugs(status, last_seen DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS bugs_fts USING fts5(title, symptom, page, jira_key, status, content='bugs',
  content_rowid='rowid', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS bugs_ai AFTER INSERT ON bugs BEGIN
  INSERT INTO bugs_fts(rowid, title, symptom, page, jira_key, status)
  VALUES (new.rowid, new.title, new.symptom, new.page, new.jira_key, new.status); END;
CREATE TRIGGER IF NOT EXISTS bugs_ad AFTER DELETE ON bugs BEGIN
  INSERT INTO bugs_fts(bugs_fts, rowid, title, symptom, page, jira_key, status)
  VALUES ('delete', old.rowid, old.title, old.symptom, old.page, old.jira_key, old.status); END;
CREATE TRIGGER IF NOT EXISTS bugs_au AFTER UPDATE OF title, symptom, page, jira_key, status ON bugs
WHEN old.title IS NOT new.title OR old.symptom IS NOT new.symptom OR old.page IS NOT new.page
  OR old.jira_key IS NOT new.jira_key OR old.status IS NOT new.status BEGIN
  INSERT INTO bugs_fts(bugs_fts, rowid, title, symptom, page, jira_key, status)
  VALUES ('delete', old.rowid, old.title, old.symptom, old.page, old.jira_key, old.status);
  INSERT INTO bugs_fts(rowid, title, symptom, page, jira_key, status)
  VALUES (new.rowid, new.title, new.symptom, new.page, new.jira_key, new.status); END;
CREATE TABLE IF NOT EXISTS sightings(run_id TEXT, src TEXT, hash TEXT, page TEXT, build TEXT, PRIMARY KEY(run_id, src, hash));
CREATE INDEX IF NOT EXISTS sightings_hash ON sightings(hash);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, mode TEXT, target TEXT, build TEXT, status TEXT,
  summary TEXT, ts TEXT, cases_pass INTEGER DEFAULT 0, cases_fail INTEGER DEFAULT 0, cases_blocked INTEGER DEFAULT 0,
  bugs_found INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS runs_ts ON runs(ts DESC);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS page_states(page TEXT NOT NULL, state_key TEXT NOT NULL, kind TEXT, trigger TEXT,
  status TEXT, build TEXT, ts TEXT, PRIMARY KEY(page, state_key));
CREATE TABLE IF NOT EXISTS transitions(from_route TEXT NOT NULL, to_route TEXT NOT NULL, trigger TEXT NOT NULL DEFAULT '',
  sample_path TEXT, kind TEXT, build TEXT, ts TEXT, PRIMARY KEY(from_route, to_route, trigger));
CREATE INDEX IF NOT EXISTS transitions_to ON transitions(to_route);
CREATE TABLE IF NOT EXISTS signals(id INTEGER PRIMARY KEY, page TEXT NOT NULL, kind TEXT NOT NULL, sig_key TEXT NOT NULL,
  sample TEXT, status TEXT NOT NULL DEFAULT 'ACTIVE', first_build TEXT, last_build TEXT, first_seen TEXT, last_seen TEXT,
  seen_runs INTEGER DEFAULT 1, first_run TEXT, last_run TEXT, UNIQUE(page, kind, sig_key));
CREATE TABLE IF NOT EXISTS questions(id INTEGER PRIMARY KEY, page TEXT NOT NULL, ticket TEXT, text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', answer TEXT, first_seen TEXT, last_seen TEXT, UNIQUE(page, text));
CREATE TABLE IF NOT EXISTS codemap(page TEXT NOT NULL, kind TEXT NOT NULL, label TEXT NOT NULL, value TEXT,
  file TEXT, repo TEXT NOT NULL, area TEXT NOT NULL, ts TEXT, src TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(page, kind, label, repo, area, src));
CREATE INDEX IF NOT EXISTS codemap_repo_area_src ON codemap(repo, area, src);
CREATE INDEX IF NOT EXISTS codemap_kind_page ON codemap(kind, page);
CREATE TABLE IF NOT EXISTS blind_spots(page TEXT NOT NULL, category TEXT NOT NULL, text TEXT NOT NULL COLLATE NOCASE,
  build TEXT, first_seen TEXT, last_seen TEXT, seen_runs INTEGER DEFAULT 1, last_run TEXT, resolved INTEGER DEFAULT 0,
  PRIMARY KEY(page, category, text));
CREATE TABLE IF NOT EXISTS observed_endpoints(method TEXT NOT NULL, path TEXT NOT NULL, status_class TEXT NOT NULL,
  route TEXT NOT NULL, build TEXT NOT NULL, ts TEXT, PRIMARY KEY(route, method, path, status_class, build));
CREATE TABLE IF NOT EXISTS trace_knowledge(id INTEGER PRIMARY KEY, topic_key TEXT NOT NULL UNIQUE, title TEXT NOT NULL,
  summary TEXT NOT NULL, routes TEXT NOT NULL, flow TEXT, consumers TEXT, repos TEXT NOT NULL, files TEXT NOT NULL,
  source_kind TEXT NOT NULL, source_ref TEXT, ts TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS trace_knowledge_ts ON trace_knowledge(ts DESC);
CREATE TABLE IF NOT EXISTS trace_hints(id INTEGER PRIMARY KEY, trace_id INTEGER NOT NULL, page TEXT NOT NULL,
  kind TEXT NOT NULL, text TEXT NOT NULL, role TEXT NOT NULL DEFAULT '', ts TEXT NOT NULL, UNIQUE(page, kind, text));
CREATE INDEX IF NOT EXISTS trace_hints_page ON trace_hints(page, ts DESC);
CREATE INDEX IF NOT EXISTS trace_hints_trace ON trace_hints(trace_id);
CREATE VIRTUAL TABLE IF NOT EXISTS trace_fts USING fts5(title, summary, flow, routes, content='trace_knowledge',
  content_rowid='id', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS trace_ai AFTER INSERT ON trace_knowledge BEGIN
  INSERT INTO trace_fts(rowid, title, summary, flow, routes)
  VALUES (new.id, new.title, new.summary, new.flow, new.routes); END;
CREATE TRIGGER IF NOT EXISTS trace_ad AFTER DELETE ON trace_knowledge BEGIN
  INSERT INTO trace_fts(trace_fts, rowid, title, summary, flow, routes)
  VALUES ('delete', old.id, old.title, old.summary, old.flow, old.routes); END;
CREATE TRIGGER IF NOT EXISTS trace_au AFTER UPDATE OF title, summary, flow, routes ON trace_knowledge
WHEN old.title IS NOT new.title OR old.summary IS NOT new.summary
  OR old.flow IS NOT new.flow OR old.routes IS NOT new.routes BEGIN
  INSERT INTO trace_fts(trace_fts, rowid, title, summary, flow, routes)
  VALUES ('delete', old.id, old.title, old.summary, old.flow, old.routes);
  INSERT INTO trace_fts(rowid, title, summary, flow, routes)
  VALUES (new.id, new.title, new.summary, new.flow, new.routes); END;
DROP INDEX IF EXISTS facts_page;
DROP INDEX IF EXISTS codemap_page;
"""


FTS_VERSION = "3"  # porter-stemmed facts_fts, bugs_fts and trace_fts
# what connect() checks to skip the upgrade: the SCHEMA text's hash, so editing SCHEMA re-runs it; bump the "1" when
# the column migrations or backfills in connect() change
SCHEMA_REV = "1." + hashlib.sha1(SCHEMA.encode(), usedforsecurity=False).hexdigest()[:8]
# pragmas of the connection only (none writes the file): a crash loses no committed run with WAL and NORMAL, only an
# OS crash may lose the last commits
CONNECTION_PRAGMAS = (
    "PRAGMA synchronous=NORMAL",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA cache_size=-16000",
    "PRAGMA journal_size_limit=16777216",
)


# meta keys of the removed orphan-route bookkeeping of the code map
def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def config(strict: bool = False) -> JsonObj:
    """The config file as a dict. strict=False: {} when it is missing or broken. strict=True: raises OSError (missing,
    unreadable) or ValueError (not JSON, or not one JSON object) so the caller can say what is wrong."""
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            raise ValueError('the file must be one JSON object: {"app": ..., "qaBaseUrl": ...}')
    except (OSError, ValueError):
        if strict:
            raise
        return {}
    return cfg


def db_path() -> Path:
    if os.environ.get("QA_MEM_DB"):
        return Path(os.environ["QA_MEM_DB"]).expanduser()
    app = "default"
    try:
        app = str(config(strict=True).get("app") or app)
    except FileNotFoundError:
        pass
    except (ValueError, OSError) as e:
        print(f"qa-mem: ignoring unreadable {CONFIG}: {e}", file=sys.stderr)
    return DATA_DIR / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', app)}.db"


class Connection(sqlite3.Connection):
    """A connection that keeps what readers compute from the DB (db_cache) until the DB changes."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cache: dict[Any, Any] = {}
        self._cache_key: tuple[int, int] | None = None

    def rollback(self) -> None:
        self._cache.clear()
        self._cache_key = None
        super().rollback()

    def close(self) -> None:
        self._cache.clear()
        self._cache_key = None
        super().close()


def db_cache(con: sqlite3.Connection) -> dict[Any, Any] | None:
    """The connection's cache of derived reads, emptied when anything changed the DB since (a write on this connection,
    a commit on another), or None: inside a transaction (it may roll back) or on a plain sqlite3 connection. Callers
    keep their values unchanged and hand out copies."""
    if not isinstance(con, Connection):
        return None
    if con.in_transaction:
        con._cache.clear()
        con._cache_key = None
        return None
    key = (con.total_changes, con.execute("PRAGMA data_version").fetchone()[0])
    if con._cache_key != key:
        con._cache.clear()
        con._cache_key = key
    return con._cache


def connect_ro(timeout: float = 5.0) -> Connection | None:
    """The memory DB opened read-only, or None when there is none: never creates, upgrades or writes it. Raises
    sqlite3.Error or OSError for the caller to handle."""
    p = db_path()
    if not p.is_file():
        return None
    con = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=timeout, factory=Connection)
    con.row_factory = sqlite3.Row
    return con


def _schema_sig(con: sqlite3.Connection) -> str:
    return f"{SCHEMA_REV}:{FTS_VERSION}:{con.execute('PRAGMA schema_version').fetchone()[0]}"


def _current(con: sqlite3.Connection) -> bool:
    """Whether the DB is as this version's connect() leaves it: nothing to create, upgrade or clean (reads only)."""
    try:
        have = dict(con.execute("SELECT key, value FROM meta WHERE key IN ('schema_sig', 'fts')").fetchall())
    except sqlite3.OperationalError:  # a new DB: no meta table yet
        return False
    return have.get("fts") == FTS_VERSION and have.get("schema_sig") == _schema_sig(con)


def connect() -> sqlite3.Connection:
    p = db_path()
    try:
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # app facts and bugs: owner only
    except OSError as e:
        raise BadInput(f"can't create the memory DB folder {p.parent}: {e.strerror}") from e
    con = sqlite3.connect(p, timeout=10, factory=Connection)
    con.row_factory = sqlite3.Row
    for pragma in CONNECTION_PRAGMAS:
        con.execute(pragma)
    if _current(con):
        return con
    for table, cols in (("bugs", {"last_run", "symptom"}), ("codemap", {"src"})):  # no migrations: refuse a pre-0.4 DB
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if have and not cols <= have:
            con.close()
            raise BadInput(
                f"{p} is from before qa-sdet 0.4 ({table} lacks {', '.join(sorted(cols - have))}): move it "
                "away; qa-mem starts a new one and /qa-sdet:qa-init maps the code again"
            )
    old_fts = con.execute("SELECT sql FROM sqlite_master WHERE name='facts_fts'").fetchone()
    if (
        old_fts and "porter" not in old_fts[0]
    ):  # 0.4 indexed whole words only: rebuild with stemming ('date' finds 'dates')
        con.executescript(
            "DROP TRIGGER IF EXISTS facts_ai; DROP TRIGGER IF EXISTS facts_ad; DROP TABLE IF EXISTS facts_fts;"
        )
    old_au = con.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='bugs_au'").fetchone()
    if old_au and "AFTER UPDATE OF" not in old_au[0]:  # before 0.22 every update (a sighting) rewrote the search index
        con.execute("DROP TRIGGER bugs_au")
    con.executescript(SCHEMA)
    backfill = {  # what rows from before a column get, instead of a later run's value
        "first_build": "UPDATE bugs SET first_build='' WHERE first_build IS NULL",  # found on a build nobody recorded:
        # never "new" on a later one
        "explored": "UPDATE pages SET explored=coalesce(last_verified, '') WHERE build IS NOT NULL AND explored IS NULL",
    }
    for table, added in (
        (
            "bugs",
            (
                "jira_key",
                "fixed_ts",
                "heuristic",
                "endpoint",
                "pattern",
                "ticket",
                "first_build",
                "last_build",
                "fixed_build",
                "regressed_count:INTEGER DEFAULT 0",
                "regressed_by",
                "filed_runs",  # the run ids that had seen it when its Jira key was stored (a JSON list)
            ),
        ),
        ("sightings", ("page", "build")),
        ("locators", ("top:INTEGER DEFAULT 0",)),  # run-cases found it outside every frame of a framed app
        ("pages", ("explored",)),
        (
            "runs",
            (
                "cases_pass:INTEGER DEFAULT 0",
                "cases_fail:INTEGER DEFAULT 0",
                "cases_blocked:INTEGER DEFAULT 0",
                "bugs_found:INTEGER DEFAULT 0",
            ),
        ),
    ):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}  # columns added within 0.4: added in place
        for col in added:
            name, _, kind = col.partition(":")
            if name not in have:
                _add_column(con, table, name, kind or "TEXT", backfill=name in backfill)
    con.execute("CREATE INDEX IF NOT EXISTS sightings_page ON sightings(page, hash)")  # page: a column added above
    if "pinned" not in {r[1] for r in con.execute("PRAGMA table_info(facts)")}:
        with con:
            con.execute("ALTER TABLE facts ADD COLUMN pinned INTEGER DEFAULT 0")
    if (meta(con, "fts") or "") != FTS_VERSION:  # a new or changed index: fill it from the tables once
        with con:
            con.execute("INSERT INTO facts_fts(facts_fts) VALUES('rebuild')")
            con.execute("INSERT INTO bugs_fts(bugs_fts) VALUES('rebuild')")
            con.execute("INSERT INTO trace_fts(trace_fts) VALUES('rebuild')")
            set_meta(con, "fts", FTS_VERSION)
    # after the search index is rebuilt (an UPDATE of bugs fires its triggers); kept in meta with its column, so an
    # upgrade stopped before it finishes it on the next open
    for (key,) in con.execute("SELECT key FROM meta WHERE key LIKE 'backfill:%'").fetchall():
        with con:
            if key.partition(":")[2] in backfill:
                con.execute(backfill[key.partition(":")[2]])
            con.execute("DELETE FROM meta WHERE key=?", (key,))
    con.execute("PRAGMA optimize")  # may create sqlite_stat1, a schema change: the signature is read after it
    with con:
        set_meta(con, "schema_sig", _schema_sig(con))
    return con


def _add_column(con: sqlite3.Connection, table: str, name: str, kind: str, backfill: bool = False) -> bool:
    """ALTER TABLE ... ADD COLUMN, and with `backfill` a `backfill:<name>` meta key in the same transaction; False when
    another process added it first (two qa-mem upgrading one database)."""
    try:
        with con:
            con.execute("BEGIN")  # sqlite3 opens no transaction for an ALTER: it would commit before the key is written
            con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            if backfill:
                set_meta(con, f"backfill:{name}", "1")
        return True
    except sqlite3.OperationalError as e:
        if "duplicate column" not in str(e):
            raise
        return False


def txt(v: object, field: str) -> str | None:
    """Scalar field as str (or None). Lists/dicts are a bad run.json, not a transient error."""
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        raise ValueError(f"'{field}' must be a string")
    return str(v)


_JSESSIONID_RE = re.compile(r"(?i);jsessionid=[^/;]*")


def norm_route(r: object) -> str:
    """'/form.html', 'http://host/form.html?x=1', '/form.html/' -> '/form.html'. Keeps SPA hash routes (#/..., #!/...)."""
    r = str(r or "").strip()
    if not r:
        return ""
    try:
        parts = urlsplit(r if "://" in r else "http://x" + ("" if r.startswith(("/", "#")) else "/") + r)
    except ValueError:  # 'http://[x': no route in it (ingest then reports the missing route; card finds no page)
        return ""
    # a Java app's URL-rewritten session (`/orders;jsessionid=…`): a parameter of its segment, new in every session
    path = mask_ids(_JSESSIONID_RE.sub("", parts.path)) or "/"
    f = parts.fragment.split("?")[0]
    bang = "!" if f.startswith("!/") else ""  # AngularJS hashbang routes: #!/incidents
    frag = mask_ids(f[len(bang) :]) if f[len(bang) :].startswith("/") else ""
    return path + (f"#{bang}{frag}" if frag else "")


def route_hash(fragment: str) -> str:
    """'#/zones/12' for a URL fragment that is an SPA route ('/zones/12?tab=log', '!/zones/12'), '' for a plain anchor."""
    f = fragment.split("?")[0]
    return f"#{f}" if f.startswith(("/", "!/")) else ""


def route_key(r: object) -> tuple[str, str]:
    """(norm_route, query): /list?a=1 and /list?a=2 are two routes of one card (two explorers, two run files); so are
    /#/list?a=1 and /#/list?a=2, an SPA hash route's query."""
    r = str(r or "").strip()
    try:
        parts = urlsplit(r if "://" in r else "http://x" + ("" if r.startswith(("/", "#")) else "/") + r)
    except ValueError:
        return norm_route(r), ""
    fq = parts.fragment.partition("?")[2] if route_hash(parts.fragment) else ""
    return norm_route(r), "&".join(x for x in (parts.query, fq) if x)


ID_SEGMENT = re.compile(
    r"\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}|"
    r":\w+|\{\w+\}|\[\.{0,3}\w+\]|<[^/>]+>|\$\{[^}/]*\}",
    re.I,
)  # route params: :id, {id}, [id], <id>


def mask_ids(path: str) -> str:
    """'/incidents/4521//' -> '/incidents/:id': one card and one bug hash for every record's detail page."""
    segs = [":id" if ID_SEGMENT.fullmatch(x) else x for x in (y.strip() for y in path.split("/")) if x]
    return ("/" + "/".join(segs)) if segs else ""


def as_text(v: object) -> str:
    return "" if v is None or isinstance(v, bool) else str(v)


def cap(s: object) -> str:
    return " ".join(as_text(s).split())[:MAX_TEXT]


LOOPBACK = {"localhost", "127.0.0.1", "::1"}


def allowed_hosts(cfg: object) -> set[str]:
    """The config's allowedHosts as the guard reads them (hooks/guard.py allowed_hosts, which imports nothing from here):
    lower case, no trailing dot or '*.'; one loopback name allows all three. tests/test_guard.py pins the two together."""
    listed = cfg.get("allowedHosts") if isinstance(cfg, dict) else None
    hosts = (
        {h.lower().strip().rstrip(".").removeprefix("*.") for h in listed if isinstance(h, str) and h.strip()}
        if isinstance(listed, list)
        else set()
    )
    return hosts | LOOPBACK if hosts & LOOPBACK else hosts


def url_allowed(url: object, hosts: Iterable[str]) -> bool:
    """An http(s) URL on one of `hosts` (or under one), refused wherever the guard's host_ok refuses: a backslash,
    user@host or a %-escaped host, which browsers resolve to another host than urlsplit reads."""
    url = as_text(url).strip()
    if "\\" in url or "@" in re.split(r"[/?#]", url.split("://", 1)[-1])[0]:
        return False
    try:
        u = urlsplit(url)
        host = (u.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return (
        u.scheme in ("http", "https")
        and bool(host)
        and "%" not in host
        and any(host == h or host.endswith("." + h) for h in hosts)
    )


_JIRA_BASE_BAD_RE = re.compile(r"[\s\\\"'<>()\[\]`]")


def jira_base_url(v: object) -> str:
    """The config's `jiraBaseUrl` as REPORT.md links a ticket under it: an http(s) URL with a host, no credentials,
    whitespace, backslash, quote, bracket or parenthesis, its trailing `/` and `/browse` dropped; '' when it is not one
    (doctor names it)."""
    if not isinstance(v, str) or not v or _JIRA_BASE_BAD_RE.search(v):
        return ""
    try:
        u = urlsplit(v)
        host = u.hostname or ""
    except ValueError:
        return ""
    if u.scheme not in ("http", "https") or not host or "@" in u.netloc or "%" in host or u.query or u.fragment:
        return ""
    base = v.rstrip("/")
    return base[: -len("/browse")] if base.endswith("/browse") else base


def norm_build(v: object) -> str:
    """Same build text however the page laid it out; empty, N/A, undefined or unknown* -> UNKNOWN."""
    build = cap(v)
    b = build.lower().strip(" .:()[]'\"")
    if b in ("", "n/a", "na", "none", "null", "undefined", "?", "-", "not found") or b.startswith(UNKNOWN):
        return UNKNOWN
    return build


_NON_WORD_RE = re.compile(r"[\W_]+")


def norm(s: object) -> str:
    return " ".join(_NON_WORD_RE.sub(" ", as_text(s).lower()).split())


def bug_hash(route: object, symptom: object) -> str:
    return hashlib.sha1(f"{norm(route)}|{norm(symptom)}".encode(), usedforsecurity=False).hexdigest()[:12]


def given_hash(raw: object) -> str:
    """The hash (or 4-12 char prefix) a run's bug names, as ingest looks it up: '<hash>', '#<hash>', '<hash> (known)';
    '' for none, 'n/a' or a Jira key ('CAFE-12' is no prefix 'cafe')."""
    raw = as_text(raw).strip()
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*-\d+", raw):
        return ""
    m = re.match(r"#?\s*([0-9a-fA-F]{4,12})\b", raw)
    return m.group(1).lower() if m else ""


def meta(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(con: sqlite3.Connection, key: str, value: object) -> None:
    con.execute("INSERT OR REPLACE INTO meta VALUES(?, ?)", (key, value))


def prefix_bounds(prefix: str) -> tuple[str, str]:
    """(lo, hi): `key >= lo AND key < hi` is `substr(key, 1, len(prefix)) = prefix` as a seek on key's index, for any
    key without the last code point (U+10FFFF) right after the prefix, as every hash is. An empty prefix: every key."""
    return prefix, prefix + "\U0010ffff"


def reclaim_space(con: sqlite3.Connection) -> bool:
    """After a bulk delete (outside a transaction): fresh planner statistics, and the file shrunk when a fifth of it or
    more is free pages. False when nothing was shrunk; a busy DB just keeps its size until the next forget."""
    if con.in_transaction:
        return False
    shrunk, before = False, _schema_sig(con)
    try:
        con.execute("PRAGMA optimize")
        free = con.execute("PRAGMA freelist_count").fetchone()[0]
        if free > 64 and free * 5 >= con.execute("PRAGMA page_count").fetchone()[0]:
            con.execute("VACUUM")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            shrunk = True
        refresh_schema_sig(con, before)
    except sqlite3.OperationalError:
        pass
    return shrunk


def optimize(con: sqlite3.Connection) -> None:
    """PRAGMA optimize after a bulk write (outside a transaction), the schema signature kept current."""
    before = _schema_sig(con)
    con.execute("PRAGMA optimize")
    refresh_schema_sig(con, before)


def refresh_schema_sig(con: sqlite3.Connection, before: str) -> None:
    """After a PRAGMA optimize or VACUUM (outside a transaction) that moved the schema version (creating sqlite_stat1,
    a VACUUM): the signature connect() checks follows it, so the next open stays on its fast path (found by audit).
    `before`: _schema_sig before it; a DB that wasn't signed as current then (another change) is left to connect()."""
    if con.in_transaction:
        return
    sig = _schema_sig(con)
    if sig != before and meta(con, "schema_sig") == before:
        with con:
            set_meta(con, "schema_sig", sig)


def dicts(obj: Mapping[str, object], key: str) -> list[JsonObj]:
    items = obj.get(key)
    if items is None:
        return []
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError(f"'{key}' must be a list of objects")
    return items


def heuristic_id(h: object) -> str:
    h = norm(h).replace(" ", "-")
    return h if h in HEURISTICS else f"other:{h}"


def coverage_result(r: object) -> str:
    """pass / fail / blocked, whatever the agent wrote: 'BLOCKED (needs --faults)', NOT_RUN and skipped
    mean not done, so the heuristic stays UNTRIED; anything else is kept short as written."""
    w = norm(r).split()
    if not w or w[0] in ("pass", "passed", "ok", "covered", "done"):
        return "pass"
    if w[0] in ("fail", "failed", "failure", "bug"):
        return "fail"
    if w[0] in ("blocked", "skipped", "skip", "untested", "na", "not", "notrun", "none", "pending", "question"):
        return "blocked"
    return cap(r)[:20]


CASE_STATUSES = ("PASS", "FAIL", "BLOCKED", "NOT_RUN", "QUESTION")
# the words REPORT.md and the Jira comment show a status by, as an agent may write them back
_CASE_ALIASES = {"INCONCLUSIVE": "QUESTION", "NOT_EXECUTED": "NOT_RUN"}
_CASE_SEP_RE = re.compile(r"[\s-]+")


def case_status(v: object) -> str | None:
    """'pass', 'Not run', 'not-run' -> PASS / NOT_RUN; 'INCONCLUSIVE', 'Not executed' -> QUESTION / NOT_RUN (the words
    the reports show); None when it isn't one of CASE_STATUSES."""
    s = _CASE_SEP_RE.sub("_", str(v or "").strip().upper())
    s = _CASE_ALIASES.get(s, s)
    return s if s in CASE_STATUSES else None


COMMIT_RE = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


GIT_SLOW: list[str | Path] = []


def git(repo: str | Path, *args: str, timeout: float = 30) -> str | None:
    """git output (text) or None. Paths stay unquoted (core.quotePath=false) so non-ASCII names round-trip."""
    try:
        r = subprocess.run(
            ["git", "-c", "core.quotePath=false", "-C", str(repo), *args],
            capture_output=True,
            encoding="utf-8",
            errors="surrogateescape",
            timeout=timeout,
        )  # a file name may not be UTF-8
    except subprocess.TimeoutExpired:
        GIT_SLOW.append(repo)  # the card stops asking (one hung git is usually all of them: a network share)
        return None
    except OSError:
        return None
    return r.stdout if r.returncode == 0 else None


def short(s: object, n: int) -> str:
    s = as_text(s)
    return s if len(s) <= n else s[: n - 1] + "…"


FRAME_MARK = ".contentFrame()."  # in a locator that names its frame, as `playwright-cli generate-locator` prints it
SHOWN_FRAME = "locator('iframe:visible').nth({}).contentFrame()."  # session.FRAME, as a locator spells it


def by_place(locator: str) -> bool:
    """Whether a locator names its frame by the frame's place among the shown ones (SHOWN_FRAME): it matches nothing
    while a dialog or a panel shows a frame before it."""
    return locator.startswith(SHOWN_FRAME.split("{}")[0])


def frame_prefix(n: int, el_id: object = "", name: object = "") -> str:
    """The frame a locator was found in, ready to go in front of it: by its id, else by its name, as `generate-locator`
    names one; else by its place among the iframes the page shows, which shifts while a dialog or a panel shows a
    frame before it. An id or a name is page text and ends up in a shell command inside double quotes: only a plain
    word is used, and none with three digits in a row (made for one page load, it names nothing on the next)."""
    plain = lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z][\w-]{0,59}", v) and not re.search(r"\d{3}", v)
    if plain(el_id):
        return f"locator('#{el_id}').contentFrame()."
    if plain(name):
        return f"locator('iframe[name={name}]').contentFrame()."
    return SHOWN_FRAME.format(n)


def in_frame(value: str, frame: str, css: bool) -> str:
    """A code-map locator as it works from the page when its element sits in `frame` (frame_prefix): a frame has no
    `page` to call `getBy…` on, and CSS is no method there, so it goes in `locator('…')`."""
    if css:
        return frame + "locator('" + value.replace("\\", "\\\\").replace("'", "\\'") + "')"
    return frame + re.sub(r"^(?:[A-Za-z_$][\w$]*\.)+", "", value.strip())


_FRAME_CSS_RE = re.compile(r"locator\(\s*(['\"])((?:(?!\1)[^\\]|\\.)*)\1\s*\)", re.S)
_UNESCAPE_RE = re.compile(r"\\(.)", re.S)
_BARE_PREFIX_RE = re.compile(r"^(?:[A-Za-z_$][\w$]*\.)+(?=getBy|locator\()")
_BARE_CSS_RE = re.compile(r"locator\(\s*(['\"])((?:(?!\1)[^\\]|\\.)*)\1\s*\)", re.S)


def frame_tail(locator: str) -> str:
    """A locator without the frame in front of it, as the code map writes the same element."""
    tail = locator.rpartition(FRAME_MARK)[2]
    css = _FRAME_CSS_RE.fullmatch(tail) if tail != locator else None
    return _UNESCAPE_RE.sub(r"\1", css.group(2)) if css else tail


def with_frame(locator: str, frame: str) -> str:
    """A locator as it works in `frame` (a FRAME: prefix, `locator('#app').contentFrame().`): unchanged with no frame or
    one that names its own."""
    if not frame or FRAME_MARK in locator:
        return locator
    return in_frame(locator, frame, css=not _CALL_RE.match(locator.strip()))


def bare_locator(locator: str) -> str:
    """A locator as the code map and a run both mean it: without the frame a run found it in, and without the `page.`
    or `this.page.` a page object's code calls it on, and CSS without the `locator('…')` around it; one spelling
    (canonical_locator) whichever quotes and spacing it was written with."""
    t = _BARE_PREFIX_RE.sub("", frame_tail(locator.strip()))
    css = _BARE_CSS_RE.fullmatch(t)  # CSS in its call is that CSS
    return _UNESCAPE_RE.sub(r"\1", css.group(2)) if css else canonical_locator(t)


# a Playwright call chain, as a locator starts: anything else (CSS, text) is kept as written
_CALL_RE = re.compile(r"(?:[A-Za-z_$][\w$]*\.)*(?:getBy\w+|locator|frameLocator)\s*\(")
_TOKEN_RE = re.compile(
    r"""\s+|(['"`])((?:(?!\1)[^\\]|\\.)*)\1|([A-Za-z_$][\w$]*|-?\d+(?:\.\d+)?)|([().,{}:\[\]])""", re.S
)
_REGEX_RE = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/[a-z]*")


_SPACED = {",": ", ", ":": ": ", "{": "{ ", "}": " }"}


def _js_string(body: str) -> str:
    """A JS string's body (from either quote) as the body of the same string in single quotes."""
    out = []
    for m in re.finditer(r"\\.|.", body, re.S):
        c = m.group()
        out.append('"' if c == '\\"' else "\\'" if c == "'" else c)
    return "'" + "".join(out) + "'"


def canonical_locator(locator: str) -> str:
    """One spelling of a Playwright locator however it was typed (found live: a run saved `"…"`, the code map `'…'`, and
    the two never matched): strings in single quotes, `{ name: 'Save', exact: true }` spacing, none around calls. CSS,
    text that is no call, and a chain it can't read stay as written."""
    s = locator.strip()
    if not _CALL_RE.match(s):
        return s
    out: list[str] = []
    i, prev = 0, ""
    while i < len(s):
        regex = s[i] == "/" and prev in ("(", ",", ":", "[")  # a regex literal, read whole
        m = (_REGEX_RE if regex else _TOKEN_RE).match(s, i)
        if not m:
            return s
        tok, i = m.group(), m.end()
        if tok.isspace():
            continue
        if m.re is _TOKEN_RE and m.group(1):
            if m.group(1) == "`" and "${" in m.group(2):
                return s  # a template that builds its text: not one locator
            tok = _js_string(m.group(2))
        if tok in ("}", ")", "]") and out and out[-1] == ", ":
            out.pop()  # a trailing comma
        if tok == "}" and out and out[-1] == "{ ":
            out[-1] = "{"  # an empty object: {}
        elif tok in _SPACED:
            tok = _SPACED[tok]
        elif prev[-1:].isalnum() and tok[:1].isalnum():
            out.append(" ")
        out.append(tok)
        prev = tok.strip() or prev
    return "".join(out)


def canonical_frame(prefix: str) -> str:
    """A frame prefix (it ends in FRAME_MARK) in canonical_locator's spelling."""
    return canonical_locator(prefix)


# what names one moment's data, not the page: it matches nothing on the next visit
_MOMENT_RES = (
    (re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{4}\b"), "a date"),
    (re.compile(r"qa-sdet-", re.I), "a test fixture's name"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I), "an id made for one record"),
)
_WIDGET_ROLES = "combobox|listbox|option|select|gridcell|treeitem|row|cell"
# a role whose name is a setting of the page, not its data, as a run that saw it once may save it
_ROLE_NAME = r"(?:'(?:[^'\\]|\\.)+'|/(?:[^/\\]|\\.)+/[a-z]*)"  # a role's name as canonical_locator spells it: not empty
_STABLE_ROLES = "button|link|tab|checkbox|radio|switch|textbox|searchbox|heading|menuitem|dialog|navigation|spinbutton"


def locator_issue(locator: str, *, strict_auto: bool = False) -> str | None:
    """Why a locator would match nothing on the next visit (None: it lasts): a snapshot ref, the whole document, a
    date, a fixture's name, a record's id, a widget found by the value it shows or a data row's number. strict_auto,
    for one a run used once and the code map doesn't name: only a stable form (a test id, label, placeholder, title,
    a fixed role's name, CSS by no position)."""
    b = bare_locator(locator)
    if re.fullmatch(r"(?:f\d+)?e\d+", b):
        return "a snapshot ref"
    if b.strip(":").lower() in ("root", "html", "body"):
        return "the whole document"
    for rx, why in _MOMENT_RES:
        if rx.search(b):
            return why
    if re.search(rf"^(?:getByRole\('(?:{_WIDGET_ROLES})'|locator\('select)[^)]*\)\.filter\(\{{ hasText", b):
        return "a widget found by the value it shows"
    if re.match(r"getByRole\('(?:gridcell|option|treeitem|row|cell)', \{ name: '[^']*\d{3}", b):
        return "a data row's name"
    if not strict_auto:
        return None
    if re.search(r"\.nth\(|:nth-|\.first\(\)|\.last\(\)", b):
        return "found by its position"
    for m in re.finditer(r"getByRole\('[^']*'(?:, \{ ([^}]*) \})?\)", b):  # found live: getByRole('dialog') saved
        if not re.search(rf"(?:^|, )name: {_ROLE_NAME}", m.group(1) or ""):  # matched any dialog on the next visit
            return "a role without a name"
    if b.startswith("getBy") and not re.match(
        rf"getBy(?:TestId|Label|Placeholder|Title|AltText)\(|getByRole\('(?:{_STABLE_ROLES})'", b
    ):
        return "a form whose name may be the page's data"
    return None


class BadInput(ValueError):
    """Bad command-line input: printed to stderr, exit 2."""


class BadOption(BadInput):
    """An unknown, repeated or empty --option: printed with the command's usage."""


def strs(obj: object, key: str) -> list[str]:
    v = obj.get(key) if isinstance(obj, dict) else None
    return [str(x) for x in v if isinstance(x, (str, int, float))] if isinstance(v, list) else []


def write(path: str | Path, text: str | bytes) -> None:
    """Atomic write via a fresh temp file (O_EXCL): a planted `.<name>.tmp` link can't redirect it outside its folder.
    Text as UTF-8 (a lone surrogate in Jira or page text replaced); bytes as they are (a path that isn't UTF-8)."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text if isinstance(text, bytes) else text.encode("utf-8", "replace"))
        # not a vulnerability (S2612): a normal file mode for reports and stamps; the DB and browser profile folders are 0700
        os.chmod(tmp, 0o644)  # NOSONAR
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# ---------- a project's qa-out ----------
def qa_out_of(path: str | Path) -> Path:
    """The qa-out folder a path belongs to: the nearest folder named qa-out at or above its real path, else
    <path>/qa-out. It holds every run of the project (Jira tickets in tickets/, text plans at its top, every other run
    in runs/), archived tickets (archive/), the code maps (init/), saved traces (traces/), the run marker, INBOX.md and
    the plugin log. hooks/guard_paths.py keeps a copy (tests/test_guard.py LibMirrorsGuard pins the two)."""
    real = Path(os.path.realpath(path))
    return next((p for p in (real, *real.parents) if p.name == "qa-out"), real / "qa-out")


def ensure_qa_out(path: str | Path) -> Path:
    """qa_out_of(path), made owner-only if missing and then listed in the repo's info/exclude. Refused when it is a link
    or no folder (a planted link must not take the project's files), or overlaps the data folder the guard keeps closed."""
    out, data = qa_out_of(path), os.path.realpath(DATA_DIR)
    inside = lambda p, r: os.path.commonpath([p, r]) == r
    if inside(str(out), data) or inside(data, str(out)):
        raise BadInput(f"{out} overlaps the qa-sdet data folder {data}")
    try:
        os.mkdir(out, 0o700)
        git_exclude(out.parent)
    except FileExistsError:
        pass
    except OSError as e:
        raise BadInput(f"can't create {out}: {e.strerror}") from e
    if os.path.islink(out) or not os.path.isdir(out):
        raise BadInput(f"not a folder: {out} (move it away)")
    return out


TICKETS_DIR = "tickets"  # qa-out/tickets/<KEY>-<slug>/: one folder per Jira ticket
ARCHIVE_DIR = "archive"  # qa-out/archive/<KEY>-<slug>/: ticket folders archived by qa-inbox
RUN_DIR_HINT = "qa-out/tickets/<run-folder>/, qa-out/runs/<run-folder>/ or qa-out/<run-folder>/"  # where a run folder sits, for errors


def _ensure_qa_subdir(path: str | Path, sub: str) -> Path:
    d = ensure_qa_out(path) / sub
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass
    except OSError as e:
        raise BadInput(f"can't create {d}: {e.strerror}") from e
    if os.path.islink(d) or not os.path.isdir(d):
        raise BadInput(f"not a folder: {d} (move it away)")
    return d


def ensure_tickets_dir(path: str | Path) -> Path:
    """qa-out/tickets of the qa-out `path` belongs to, made owner-only (with its qa-out) if missing. Refused when it is a link or no folder: a
    planted link must not take the ticket folders elsewhere."""
    return _ensure_qa_subdir(path, TICKETS_DIR)


def ensure_archive_dir(path: str | Path) -> Path:
    """qa-out/archive of the qa-out `path` belongs to, made owner-only (with its qa-out) if missing. Refused when it is
    a link or no folder: a planted link must not take archived ticket folders elsewhere."""
    return _ensure_qa_subdir(path, ARCHIVE_DIR)


def git_exclude(project: str | Path, entries: tuple[str, ...] = ("qa-out/", ".playwright-cli/")) -> None:
    """Keep run output out of commits: list `entries` in the repo's info/exclude (works in worktrees and submodules)."""
    out = git(project, "rev-parse", "--git-path", "info/exclude")
    if not out or not out.strip():
        return
    path = Path(out.strip())
    path = path if path.is_absolute() else Path(project) / path
    try:  # bytes: a Latin-1 comment in someone's exclude file must not stop the run
        text = path.read_text(encoding="utf-8", errors="surrogateescape") if path.exists() else ""
    except OSError:
        return
    have = {x.strip().strip("/") for x in text.splitlines()}
    missing = [e for e in entries if e.strip("/") not in have]
    if missing:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(("\n" if text and not text.endswith("\n") else "") + "".join(e + "\n" for e in missing))
        except OSError:
            pass  # an unwritable .git: the run still works, the output just isn't git-ignored


# qa-out's folders that hold runs, archived tickets, code maps, saved traces (/qa-sdet:qa-plan --trace --save) or bug
# drafts: no run folder themselves. hooks/guard.py keeps a copy (tests/test_guard.py LibMirrorsGuard pins the two)
RUN_ROOTS_ONLY = ("runs", TICKETS_DIR, ARCHIVE_DIR, "init", "traces", "bug-drafts")


def is_run_dir(run: str | Path) -> bool:
    """A run folder's place: qa-out/tickets/<run-folder> (a ticket's), qa-out/runs/<run-folder> (an explore run's) or qa-out/<run-folder>
    (a text plan's, or a ticket's from before tickets/; not one of RUN_ROOTS_ONLY)."""
    run = Path(os.path.realpath(run))
    return (run.parent.name == "qa-out" and run.name not in RUN_ROOTS_ONLY) or (
        run.parent.name in (TICKETS_DIR, "runs") and run.parent.parent.name == "qa-out"
    )


def project_of(run: str | Path) -> Path | None:
    """The project folder of a run folder (the folder holding its qa-out), or None for anything else."""
    return qa_out_of(run).parent if is_run_dir(run) else None
