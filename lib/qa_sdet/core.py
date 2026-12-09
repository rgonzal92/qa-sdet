"""Config, the DB connection and schema, constants, and helpers the other modules share."""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

# subprocess, tempfile and urllib.parse load in the one function each that uses them: every qa-mem call paid about
# 7 ms for them (#207)

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true); importing typing costs every call ~5 ms
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Callable, Iterable, Mapping
    from dataclasses import dataclass as record
    from dataclasses import replace
    from typing import Any

    from .contracts import BugRefKind, JsonObj
else:

    def record(cls):
        """What `dataclasses.dataclass` is to the type checker, without its import (6 ms on every call): the class's
        annotations name its fields, and it gets an __init__ that takes each of them, by position or by name. A class
        value is the field's default. Its values are vars(record), in field order. Fields only: no comparison, no
        repr, no field(), no inheritance."""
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
            vars(self).update({n: given[n] if n in given else defaults[n] for n in names})

        cls.__init__ = __init__
        return cls

    def replace(rec, /, **changes):
        """What `dataclasses.replace` is to the type checker: a copy of a record with the fields `changes` names
        changed, without its import. An unknown field is refused."""
        values = vars(rec)
        if unknown := changes.keys() - values.keys():
            raise TypeError(f"{type(rec).__name__} has no field {', '.join(sorted(unknown))}")
        return type(rec)(**{**values, **changes})


CONFIG = Path(os.environ.get("QA_SDET_CONFIG") or "~/.config/qa-sdet/config.json").expanduser()
DATA_DIR = Path(os.environ.get("QA_SDET_DATA") or "~/.local/share/qa-sdet").expanduser()
MAX_TEXT = 300
MAX_FACTS, MAX_COVERAGE, MAX_RUNS = 100, 400, 2000  # per page, per page, total
MAX_LOCATORS = 200  # confirmed locators kept per page: a crawl confirms every mapped one (about 90 on a busy page)
MAX_TRACES, MAX_TRACE_HINTS, MAX_PAGE_TRACE_HINTS, MAX_TRACE_FILES, TRACE_TTL_DAYS = (
    100,
    30,
    120,
    30,
    30,
)  # total traces, per trace+page+kind, per page+kind, per trace files, days
# a plan's confirmed affected locations kept per trace: a shared component on 20 pages, in two page states each
MAX_TRACE_LOCATIONS = 40
UNKNOWN = "unknown"
# a link or in-page state that ends the session or destroys data: never followed, opened or listed (the in-page
# harvester of session.HARVESTER_JS has the same pattern)
SKIP_LINK_RE = re.compile(r"log[ _-]?(out|off)|sign[ _-]?(out|off)|end[ _-]?session|delete|remove", re.I)
# a menu's item acts or navigates when clicked: no page state (its opener is one). Found live: a shell's nav, profile
# menu and tenant switcher were 16 of a page's 17 states, on every page
MENU_ITEM = "menuitem"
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

# facts and questions (decisions once answered): `scope` is the one tenant a row holds for, NULL every tenant (ADR
# 0016). One text is kept once per scope by a unique index on the scope as '' for NULL: SQLite can't drop the
# UNIQUE(page, [kind,] text) a database from before the scope made the table with, so connect() rebuilds such a table
# once (_scope_keys)
FACTS_TABLE = """{}(id INTEGER PRIMARY KEY, page TEXT NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, source TEXT, build TEXT, ts TEXT, stale INTEGER DEFAULT 0, pinned INTEGER DEFAULT 0, scope TEXT)"""
QUESTIONS_TABLE = """{}(id INTEGER PRIMARY KEY, page TEXT NOT NULL, ticket TEXT,
  text TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', answer TEXT, first_seen TEXT, last_seen TEXT, scope TEXT)"""

SCHEMA = (
    """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS pages(route TEXT PRIMARY KEY, name TEXT, build TEXT, last_verified TEXT, explored TEXT);
"""
    + "CREATE TABLE IF NOT EXISTS "
    + FACTS_TABLE.format("facts")
    + """;
CREATE UNIQUE INDEX IF NOT EXISTS facts_key ON facts(page, kind, text, coalesce(scope, ''));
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
"""
    + "CREATE TABLE IF NOT EXISTS "
    + QUESTIONS_TABLE.format("questions")
    + """;
CREATE UNIQUE INDEX IF NOT EXISTS questions_key ON questions(page, text, coalesce(scope, ''));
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
  source_kind TEXT NOT NULL, source_ref TEXT, ts TEXT NOT NULL, ingested_at TEXT);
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
)


FTS_VERSION = "3"  # porter-stemmed facts_fts, bugs_fts and trace_fts
# what connect() checks to skip the upgrade: the SCHEMA text's hash, so editing SCHEMA re-runs it; bump the "2" when
# the column migrations or backfills in connect() change
SCHEMA_REV = "3." + hashlib.sha1(SCHEMA.encode(), usedforsecurity=False).hexdigest()[:8]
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


def week_ago() -> str:
    """A week before now, as now() writes it: a run that couldn't read the build vouches for what it saw this long."""
    import time  # (os has loaded it)

    return datetime.fromtimestamp(time.time() - 7 * 86400, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def cached(con: sqlite3.Connection, key: object, compute: Callable[[], Any]) -> Any:
    """compute(), kept on the connection until the DB changes (db_cache); the value is shared: never change it."""
    cache = db_cache(con)
    if cache is None:
        return compute()
    if key not in cache:
        cache[key] = compute()
    return cache[key]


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
    try:
        if not _current(con):
            _upgrade(con, p)
    except BaseException:
        con.close()  # a failed upgrade must not leave the DB open (a ResourceWarning a later test's stderr caught)
        raise
    return con


def _upgrade(con: sqlite3.Connection, p: Path) -> None:
    """Bring an older memory DB to the current schema, in place; BadInput for one from before qa-sdet 0.4."""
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
    _scope_keys(con)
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
        ("trace_knowledge", ("ingested_at",)),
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


SCOPED = (("facts", FACTS_TABLE, ("facts_ai", "facts_ad")), ("questions", QUESTIONS_TABLE, ()))


def _scope_keys(con: sqlite3.Connection) -> None:
    """Facts and questions tables from before the tenant scope (#29), made with UNIQUE(page, [kind,] text), rebuilt
    with the `scope` column and without that constraint: SQLite can't drop a table's constraint, and while it stands
    one text can't be kept for two tenants. Every row keeps its id (the facts search index points at it) and holds for
    every tenant; SCHEMA, run next, puts back the triggers dropped with the old table and adds the unique index on the
    scope. The upgrade is one-way (an older qa-mem can't write these tables after it), so the DB is copied first
    (backup_db). Both tables in one transaction: a failure leaves the database as it was, and a second qa-mem
    upgrading the same database finds it done."""
    if not _unscoped(con):
        return
    backup_db(con, "before-tenant-scope")
    with con:
        con.execute("BEGIN IMMEDIATE")
        for table, ddl, triggers in SCOPED:
            if table not in _unscoped(con):
                continue
            cols = ",".join(r[1] for r in con.execute(f"PRAGMA table_info({table})"))
            con.execute("CREATE TABLE " + ddl.format(f"{table}_scoped"))
            con.execute(f"INSERT INTO {table}_scoped({cols}) SELECT {cols} FROM {table}")
            for t in triggers:
                con.execute(f"DROP TRIGGER IF EXISTS {t}")
            con.execute(f"DROP TABLE {table}")
            con.execute(f"ALTER TABLE {table}_scoped RENAME TO {table}")


def _unscoped(con: sqlite3.Connection) -> list[str]:
    """The tables of SCOPED that exist without their `scope` column."""
    out = []
    for table, _, _ in SCOPED:
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        if have and "scope" not in have:
            out.append(table)
    return out


def scope_column(con: sqlite3.Connection, table: str, alias: str = "") -> str:
    """What a read-only reader (connect_ro, which never upgrades) selects for `table`'s scope: `<alias>scope`, or NULL
    on a database not yet upgraded, where every row holds for every tenant."""
    have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    return f"{alias}scope" if "scope" in have else "NULL AS scope"


def backup_db(con: sqlite3.Connection, tag: str = "backup") -> Path:
    """A copy of the memory DB as it stands (WAL included) beside it, `<name>-<tag>-<UTC time>.db`, never over a file
    that is there: before `forget findings` and the one-way tenant-scope upgrade. Its path."""
    src = db_path()
    stem, n = f"{src.stem}-{tag}-{datetime.now(UTC):%Y%m%d-%H%M%S}", 1
    while True:  # a name of its own: a second run within the second wrote the emptied DB over the only copy
        backup = src.with_name(f"{stem}{'' if n == 1 else f'-{n}'}.db")
        try:
            os.close(os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            break
        except FileExistsError:
            n += 1
    con.commit()
    copy = sqlite3.connect(backup)
    try:
        con.backup(copy)
    finally:
        copy.close()
    return backup


def tenant(con: sqlite3.Connection, raw: object) -> str | None:
    """Tenant `raw` as memory spells it (ADR 0016): its spaces collapsed, then the spelling memory already keeps for a
    tenant of the same name in any case (casefold), so `tenant b` and `Tenant B` are one; None for no name."""
    name = cap(raw)
    if not name:
        return None
    key = name.casefold()
    for (have,) in con.execute(
        "SELECT scope FROM facts WHERE scope IS NOT NULL UNION SELECT scope FROM questions WHERE scope IS NOT NULL "
        "UNION SELECT value FROM meta WHERE key='tenant'"
    ):
        if have.casefold() == key:
            return have
    return name


def same_tenant(a: object, b: object) -> bool:
    """Whether two tenant names are one tenant: equal after their spaces collapse, in any case."""
    return bool(cap(a)) and cap(a).casefold() == cap(b).casefold()


def last_tenant(con: sqlite3.Connection) -> str | None:
    """The newest run's tenant (ingest keeps it), as memory spells it: what cards filter by; None before any run read
    one."""
    said = meta(con, "tenant")
    return tenant(con, said) if said else None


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
SECTION_SEGMENT = "section"  # `<host route>#/section/<group>/<title path>`: a section's made-up route (ADR 0015)
_SECTION_HOSTS: dict[str, frozenset[str]] = {}  # section_hosts, read once a process


def section_hosts() -> frozenset[str]:
    """The config's `sectionHosts` as routes, read once a process (reset_section_hosts: after the config changed). An
    entry that is no route path, or holds a `#` or `?`, names no host (qa-mem doctor says so)."""
    if "" not in _SECTION_HOSTS:
        listed = config().get("sectionHosts")
        _SECTION_HOSTS[""] = frozenset(
            norm_route(h)  # no `#` in it: norm_route never comes back here
            for h in (listed if isinstance(listed, list) else ())
            if isinstance(h, str) and h.strip().startswith("/") and not {"#", "?"} & set(h)
        )
    return _SECTION_HOSTS[""]


def reset_section_hosts() -> None:
    _SECTION_HOSTS.clear()


def norm_route(r: object) -> str:
    """'/form.html', 'http://host/form.html?x=1', '/form.html/' -> '/form.html'. Keeps SPA hash routes (#/..., #!/...);
    a section route on a host route sectionHosts lists keeps its titles, lower case, a space as `-` (ADR 0015)."""
    from urllib.parse import urlsplit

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
    rest = f[len(bang) :] if f[len(bang) :].startswith("/") else ""
    segs = _segments(rest)
    if not bang and segs[:1] == [SECTION_SEGMENT] and path in section_hosts():  # tree titles, never record ids
        # the whole fragment: a `?` there is a title's own, never a query (found by the code audit: `Faults? Active`
        # and `Faults? History` were one key)
        frag = "/" + "/".join(map(section_title, _segments(parts.fragment)))
    else:
        frag = mask_ids(rest)
    return path + (f"#{bang}{frag}" if frag else "")


@record
class Section:
    """A section of an app that keeps its URL, read from its made-up route (ADR 0015)."""

    route: str  # `<host route>#/section/<group>/<title path>`, normalized
    host: str  # the host page's route: page-start opens it, without the section part
    group: str  # the group whose record the explorer picks first
    titles: list[str]  # the tree titles to click after it, in order; [] for the group's own screen


def section_title(title: str) -> str:
    """A tree title as a section route spells it: lower case, a space as `-`, its own slash as `%2f`
    (`Entry/Exit` -> `entry%2fexit`), so a title is one segment of the title path and never two, and its own `?` as
    `%3f`, so no reader takes the rest of it for a query."""
    return "-".join(title.lower().split()).replace("/", "%2f").replace("?", "%3f")


def section_of(route: object) -> Section | None:
    """The section a route names, when its host route is one sectionHosts lists
    ('/workspace#/section/group-a/settings/general' -> host /workspace, group group-a, titles settings, general); a
    title's own slash, written `%2F`, comes back as the slash the tree shows (`entry%2fexit` -> `entry/exit`), and
    its `%3F` as the `?`."""
    r = norm_route(route)
    host, mark, rest = r.partition(f"#/{SECTION_SEGMENT}/")
    if not mark or host not in section_hosts():
        return None
    group, *titles = (x.replace("%2f", "/").replace("%3f", "?") for x in rest.split("/"))
    return Section(route=r, host=host, group=group, titles=titles)


def route_hash(fragment: str) -> str:
    """'#/zones/12' for a URL fragment that is an SPA route ('/zones/12?tab=log', '!/zones/12'), '' for a plain anchor."""
    f = fragment.split("?")[0]
    return f"#{f}" if f.startswith(("/", "!/")) else ""


def route_key(r: object) -> tuple[str, str]:
    """(norm_route, query): /list?a=1 and /list?a=2 are two routes of one card (two explorers, two run files); so are
    /#/list?a=1 and /#/list?a=2, an SPA hash route's query. A section route has none in its fragment: a `?` there is
    a tree title's own (norm_route keeps it). Query pairs are canonicalized (sorted, decoded and re-encoded) so
    reordered or differently percent-encoded params name one page."""
    from urllib.parse import parse_qsl, urlencode, urlsplit

    r = str(r or "").strip()
    page = norm_route(r)
    try:
        parts = urlsplit(r if "://" in r else "http://x" + ("" if r.startswith(("/", "#")) else "/") + r)
    except ValueError:
        return page, ""
    host, _, frag = page.partition("#")
    section = _segments(frag)[:1] == [SECTION_SEGMENT] and host in section_hosts()
    fq = parts.fragment.partition("?")[2] if route_hash(parts.fragment) and not section else ""
    raw = "&".join(x for x in (parts.query, fq) if x)
    if not raw:
        return page, ""
    return page, urlencode(sorted(parse_qsl(raw, keep_blank_values=True)), safe="[]")


def keyed_route(r: object) -> str:
    """A route as dispatch keys it, in one text: path and query (/list?a=1 and /list?a=2 are two briefs, run files and
    --cases); '' for no route."""
    path, query = route_key(r)
    return path + (f"?{query}" if path and query else "")


def same_page(a: object, b: object) -> bool:
    """Whether two routes name one page, as a verdict and the impact map compare a case's, a run's and a bug's: one
    path, and one query when both have one (found by the code audit: a query-routed app's /index.php?page=zones and
    ?page=maps read as one page, so a run blocked on one blocked the other's ticket). One written with no query is any
    query's page: nothing a reader took for the same page before is another now."""
    (pa, qa), (pb, qb) = route_key(a), route_key(b)
    return bool(pa) and pa == pb and (not qa or not qb or qa == qb)


ID_SEGMENT = re.compile(
    r"\d+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{16,}|"
    r":\w+|\{\w+\}|\[\.{0,3}\w+\]|<[^/>]+>|\$\{[^}/]*\}",
    re.I,
)  # route params: :id, {id}, [id], <id>


def _segments(path: str) -> list[str]:
    return [x for x in (y.strip() for y in path.split("/")) if x]


def mask_ids(path: str) -> str:
    """'/incidents/4521//' -> '/incidents/:id': one card and one bug hash for every record's detail page."""
    segs = [":id" if ID_SEGMENT.fullmatch(x) else x for x in _segments(path)]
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
    from urllib.parse import urlsplit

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
    from urllib.parse import urlsplit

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
    """A bug's hash: its route and symptom as `norm` reads them. Never changed: drafts, run files and Jira comments
    hold these. `norm` folds pages memory keeps apart (`/Admin/Users`, `/admin/users`) into one text, so a bug on the
    second gets page_bug_hash when the first has this one (bug_memory.new_hash)."""
    return hashlib.sha1(f"{norm(route)}|{norm(symptom)}".encode(), usedforsecurity=False).hexdigest()[:12]


def page_bug_hash(route: object, symptom: object) -> str:
    """The hash of a bug whose bug_hash another page's bug holds already: bug_hash's text with `|` and the route as
    memory keeps its pages (norm_route: letter case and punctuation kept) after it, so each page has its own."""
    text = f"{norm(route)}|{norm(symptom)}|{norm_route(route)}"
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:12]


# a Jira key, the one rule (workspace.KEY_RE is this): upper case letters, digits or underscore, two characters or
# more before its dash; ASCII: Jira keys never hold other digits
KEY_RE = re.compile(r"[A-Z][A-Z0-9_]+-\d+", re.ASCII)


@record
class BugRef:
    """A bug reference (GLOSSARY.md): what a bug's `hash` or a case's `bug` names; bug_ref and bug_refs_in read one."""

    kind: BugRefKind  # a draft's BUG-n, a known bug's hash, a Jira key, or none
    value: str  # `BUG-n`; the hash, lower case, at most 12 characters; the Jira key as written; '' for none


_DRAFT_REF_RE = re.compile(r"BUG-(\d+)", re.I | re.ASCII)
_HASH_REF_RE = re.compile(r"#?\s*([0-9a-fA-F]{4,})\b")
# bug_refs_in's one pass: BUG-n in any case, a Jira key as written, a hash of 12 characters exactly; each a word
_REFS_RE = re.compile(rf"\b(?:(?i:{_DRAFT_REF_RE.pattern})|({KEY_RE.pattern})|([0-9a-fA-F]{{12}}))\b", re.ASCII)
# words shaped like a Jira key whose letters name no project unless the caller's projects do (bug_refs_in, #231): the
# plan's own AC and case ids (AC-2, TC-12), and a standard's, an encoding's or a clock's name (HTTP-500, UTF-8,
# ISO-8601, SHA-256, UTC-5)
NOT_PROJECTS = frozenset(
    "AC TC HTTP HTTPS UTF UCS ISO IEC IEEE RFC SHA MD CRC HMAC AES RSA TLS SSL CVE CWE ECMA ES ANSI ASCII WCAG MPEG "
    "PEP UTC GMT IPV".split()
)


def config_projects(cfg: JsonObj | None = None) -> frozenset[str]:
    """The Jira projects the config names (jiraKeyPrefix, jiraProject), upper case; `cfg`: the config read already."""
    cfg = config() if cfg is None else cfg
    return frozenset(p for p in (str(cfg.get(k) or "").strip().upper() for k in ("jiraKeyPrefix", "jiraProject")) if p)


def bug_ref(raw: object) -> BugRef:
    """What one bug's `hash` names: BUG-n in any case (a draft's id), a Jira key as written (KEY_RE, never upper-cased:
    'CAFE-12' is no prefix 'cafe', 'proj-12' no key), else a known bug's hash: a 4-12 character prefix, written
    '<hash>', '#<hash>' or '<hash> (known)' (a longer one is cut to 12); else none ('n/a', 'TBD', 'new', blank)."""
    raw = as_text(raw).strip()
    if m := _DRAFT_REF_RE.fullmatch(raw):
        return BugRef("draft", f"BUG-{m.group(1)}")
    if KEY_RE.fullmatch(raw):
        return BugRef("jira", raw)
    if m := _HASH_REF_RE.match(raw):
        return BugRef("hash", m.group(1)[:12].lower())
    return BugRef("none", "")


def bug_refs_in(text: object, projects: Iterable[str] | None = None) -> tuple[BugRef, ...]:
    """The bug references a case's free-text `bug` names, in its order, each once ("BUG-2, 61e2ff0fb387, see BUG-2"):
    as bug_ref reads them, but a hash counts only at 12 characters exactly, so words like `face` and `beef` name none,
    and a key-shaped word of NOT_PROJECTS (HTTP-500, UTF-8, AC-2, TC-12) only when `projects` names its project: a Jira
    project called TC is possible. `projects`: the Jira projects the caller knows, upper case; None: the config's
    (config_projects), read only when such a word is there. () for none."""
    seen: dict[tuple[str, str], BugRef] = {}
    known = None if projects is None else frozenset(projects)
    for m in _REFS_RE.finditer(as_text(text)):
        n, key, h = m.groups()
        if key and (project := key.rsplit("-", 1)[0]) in NOT_PROJECTS:
            known = config_projects() if known is None else known
            if project not in known:
                continue
        ref = BugRef("draft", f"BUG-{n}") if n else BugRef("jira", key) if key else BugRef("hash", h.lower())
        seen.setdefault((ref.kind, ref.value), ref)
    return tuple(seen.values())


def given_hash(raw: object) -> str:
    """The hash (or 4-12 char prefix) a run's bug names, as ingest looks it up (bug_ref); '' for any other reference."""
    ref = bug_ref(raw)
    return ref.value if ref.kind == "hash" else ""


def match_hash_unique(needle: str, candidates: Iterable[str]) -> str | None:
    """The one of `candidates` (bug hashes or 4-12 character prefixes) that `needle` names: either starts with the
    other. None for no needle, none or several (found by audit: a 4-character prefix took another bug's Jira key)."""
    if not needle:
        return None
    hits = {h for h in candidates if h and (h.startswith(needle) or needle.startswith(h))}
    return hits.pop() if len(hits) == 1 else None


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
    not_done = ("blocked", "skipped", "skip", "untested", "na", "not", "notrun", "none", "pending", "question")
    if w[0] in not_done or w[:2] == ["n", "a"]:  # `N/A` reads as two words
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


# why a case is BLOCKED (GLOSSARY, Block reason; `qa-mem case --blocked-by`): report_blocks.BLOCKED_SAID words each
BLOCK_REASONS = (
    "approval",
    "declined",
    "precheck",
    "setup",
    "compatibility",
    "sign-in",
    "page",
    "bug",
    "person",
    "rule",
    "other",
)


def block_reason(v: object) -> str:
    """A BLOCKED case's reason, one of BLOCK_REASONS: `other` for none or one that is none (a run file from before the
    reasons, or a case `qa-mem record` wrote)."""
    s = str(v or "").strip().lower()
    return s if s in BLOCK_REASONS else "other"


COMMIT_RE = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


GIT_SLOW: list[str | Path] = []


def git(repo: str | Path, *args: str, timeout: float = 30) -> str | None:
    """git output (text) or None. Paths stay unquoted (core.quotePath=false) so non-ASCII names round-trip, and a
    diff names its files from the top-level unless the call asks `--relative` (diff.relative=false: with the user's
    own set, a ticket's change in a folder of a larger repository read as outside the folder)."""
    import subprocess

    try:
        r = subprocess.run(
            ["git", "-c", "core.quotePath=false", "-c", "diff.relative=false", "-C", str(repo), *args],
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
    import tempfile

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


def ensure_runs_dir(path: str | Path) -> Path:
    """qa-out/runs of the qa-out `path` belongs to, made owner-only (with its qa-out) if missing. Refused when it is a
    link or no folder: a planted link must not take run folders elsewhere."""
    return _ensure_qa_subdir(path, "runs")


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
