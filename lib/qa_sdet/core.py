"""Config, the DB connection and schema, constants, and helpers the other modules share."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true); importing typing costs every call ~5 ms
if TYPE_CHECKING:  # NOSONAR
    from collections.abc import Iterable, Mapping
    from dataclasses import dataclass as record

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
        if any(a in defaults and b not in defaults for a, b in zip(names, names[1:])):
            raise TypeError(f"{cls.__name__}: a field without a default follows one with a default")

        def __init__(self, *args, **fields):
            given = dict(zip(names, args))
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
# each project's home: its plugin log, INBOX.md, init map, run marker and every run that is no ticket's or plan's (qa-out
# holds those only). Absolute paths only: a relative one would name another folder in every cwd. hooks/guard_paths.py
# keeps a copy of PROJECTS and project_home (tests/test_guard.py LibMirrorsGuard pins the two).
_PROJECTS_ENV = os.path.expanduser(os.environ.get("QA_SDET_PROJECTS") or "")
PROJECTS = Path(_PROJECTS_ENV if os.path.isabs(_PROJECTS_ENV) else "~/.local/share/qa-sdet-projects").expanduser()
MAX_TEXT = 300
MAX_FACTS, MAX_COVERAGE, MAX_RUNS = 100, 400, 2000  # per page, per page, total
MAX_LOCATORS = 200  # confirmed locators kept per page: a crawl confirms every mapped one (about 90 on a busy page)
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
CREATE TABLE IF NOT EXISTS pages(route TEXT PRIMARY KEY, name TEXT, build TEXT, last_verified TEXT);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY, page TEXT NOT NULL, kind TEXT NOT NULL,
  text TEXT NOT NULL, source TEXT, build TEXT, ts TEXT, stale INTEGER DEFAULT 0, pinned INTEGER DEFAULT 0,
  UNIQUE(page, kind, text));
CREATE INDEX IF NOT EXISTS facts_page ON facts(page, kind);
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(text, content='facts', content_rowid='id',
  tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS facts_ai AFTER INSERT ON facts BEGIN
  INSERT INTO facts_fts(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS facts_ad AFTER DELETE ON facts BEGIN
  INSERT INTO facts_fts(facts_fts, rowid, text) VALUES ('delete', old.id, old.text); END;
CREATE TABLE IF NOT EXISTS locators(page TEXT, name TEXT, locator TEXT, build TEXT,
  last_verified TEXT, stale INTEGER DEFAULT 0, PRIMARY KEY(page, name));
CREATE TABLE IF NOT EXISTS coverage(page TEXT, target TEXT, heuristic TEXT, result TEXT, build TEXT,
  run_id TEXT, ts TEXT, PRIMARY KEY(page, target, heuristic, build));
CREATE INDEX IF NOT EXISTS coverage_page ON coverage(page, build);
CREATE TABLE IF NOT EXISTS bugs(hash TEXT PRIMARY KEY, page TEXT, title TEXT, severity TEXT,
  classification TEXT, status TEXT DEFAULT 'OPEN', draft_path TEXT, first_seen TEXT, last_seen TEXT,
  seen_count INTEGER DEFAULT 1, last_run TEXT, symptom TEXT, jira_key TEXT, fixed_ts TEXT, heuristic TEXT, endpoint TEXT,
  pattern TEXT, ticket TEXT, first_build TEXT, last_build TEXT, fixed_build TEXT, regressed_count INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS bugs_page ON bugs(page, status);
CREATE VIRTUAL TABLE IF NOT EXISTS bugs_fts USING fts5(title, symptom, page, jira_key, status, content='bugs',
  content_rowid='rowid', tokenize='porter unicode61');
CREATE TRIGGER IF NOT EXISTS bugs_ai AFTER INSERT ON bugs BEGIN
  INSERT INTO bugs_fts(rowid, title, symptom, page, jira_key, status)
  VALUES (new.rowid, new.title, new.symptom, new.page, new.jira_key, new.status); END;
CREATE TRIGGER IF NOT EXISTS bugs_ad AFTER DELETE ON bugs BEGIN
  INSERT INTO bugs_fts(bugs_fts, rowid, title, symptom, page, jira_key, status)
  VALUES ('delete', old.rowid, old.title, old.symptom, old.page, old.jira_key, old.status); END;
CREATE TRIGGER IF NOT EXISTS bugs_au AFTER UPDATE ON bugs BEGIN
  INSERT INTO bugs_fts(bugs_fts, rowid, title, symptom, page, jira_key, status)
  VALUES ('delete', old.rowid, old.title, old.symptom, old.page, old.jira_key, old.status);
  INSERT INTO bugs_fts(rowid, title, symptom, page, jira_key, status)
  VALUES (new.rowid, new.title, new.symptom, new.page, new.jira_key, new.status); END;
CREATE TABLE IF NOT EXISTS sightings(run_id TEXT, src TEXT, hash TEXT, page TEXT, build TEXT, PRIMARY KEY(run_id, src, hash));
CREATE INDEX IF NOT EXISTS sightings_hash ON sightings(hash);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, mode TEXT, target TEXT, build TEXT, status TEXT,
  summary TEXT, ts TEXT, cases_pass INTEGER DEFAULT 0, cases_fail INTEGER DEFAULT 0, cases_blocked INTEGER DEFAULT 0,
  bugs_found INTEGER DEFAULT 0);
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
CREATE INDEX IF NOT EXISTS codemap_page ON codemap(page, kind);
CREATE TABLE IF NOT EXISTS blind_spots(page TEXT NOT NULL, category TEXT NOT NULL, text TEXT NOT NULL COLLATE NOCASE,
  build TEXT, first_seen TEXT, last_seen TEXT, seen_runs INTEGER DEFAULT 1, last_run TEXT, resolved INTEGER DEFAULT 0,
  PRIMARY KEY(page, category, text));
CREATE TABLE IF NOT EXISTS observed_endpoints(method TEXT NOT NULL, path TEXT NOT NULL, status_class TEXT NOT NULL,
  route TEXT NOT NULL, build TEXT NOT NULL, ts TEXT, PRIMARY KEY(route, method, path, status_class, build));
"""


FTS_VERSION = "2"  # porter-stemmed facts_fts, and bugs_fts

# meta keys of the removed orphan-route bookkeeping of the code map
STALE_META = (
    "(key IN ('codemap_routes_at_scan', 'codemap_lost', 'codemap_scan_repos') "
    "OR key LIKE 'codemap_reread:%' OR key LIKE 'codemap_pending:%')"
)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


def connect() -> sqlite3.Connection:
    p = db_path()
    try:
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # app facts and bugs: owner only
    except OSError as e:
        raise BadInput(f"can't create the memory DB folder {p.parent}: {e.strerror}") from e
    con = sqlite3.connect(p, timeout=10)
    con.row_factory = sqlite3.Row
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
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(bugs)")}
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
    if "pinned" not in {r[1] for r in con.execute("PRAGMA table_info(facts)")}:
        with con:
            con.execute("ALTER TABLE facts ADD COLUMN pinned INTEGER DEFAULT 0")
    if (meta(con, "fts") or "") != FTS_VERSION:  # a new or changed index: fill it from the tables once
        with con:
            con.execute("INSERT INTO facts_fts(facts_fts) VALUES('rebuild')")
            con.execute("INSERT INTO bugs_fts(bugs_fts) VALUES('rebuild')")
            set_meta(con, "fts", FTS_VERSION)
    # after the search index is rebuilt (an UPDATE of bugs fires its triggers); kept in meta with its column, so an
    # upgrade stopped before it finishes it on the next open
    for (key,) in con.execute("SELECT key FROM meta WHERE key LIKE 'backfill:%'").fetchall():
        with con:
            if key.partition(":")[2] in backfill:
                con.execute(backfill[key.partition(":")[2]])
            con.execute("DELETE FROM meta WHERE key=?", (key,))
    if con.execute(
        f"SELECT 1 FROM meta WHERE {STALE_META} LIMIT 1"
    ).fetchone():  # one-time clean-up (read first: no write lock)
        with con:
            con.execute(f"DELETE FROM meta WHERE {STALE_META}")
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
    path = mask_ids(re.sub(r"(?i);jsessionid=[^/;]*", "", parts.path)) or "/"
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


def norm_build(v: object) -> str:
    """Same build text however the page laid it out; empty, N/A, undefined or unknown* -> UNKNOWN."""
    build = cap(v)
    b = build.lower().strip(" .:()[]'\"")
    if b in ("", "n/a", "na", "none", "null", "undefined", "?", "-", "not found") or b.startswith(UNKNOWN):
        return UNKNOWN
    return build


def norm(s: object) -> str:
    return " ".join(re.sub(r"[\W_]+", " ", as_text(s).lower()).split())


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


def case_status(v: object) -> str | None:
    """'pass', 'Not run', 'not-run' -> PASS / NOT_RUN; None when it isn't one of CASE_STATUSES."""
    s = re.sub(r"[\s-]+", "_", str(v or "").strip().upper())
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


def frame_tail(locator: str) -> str:
    """A locator without the frame in front of it, as the code map writes the same element."""
    tail = locator.rpartition(FRAME_MARK)[2]
    css = re.fullmatch(r"locator\('((?:[^'\\]|\\.)*)'\)", tail, re.S) if tail != locator else None
    return re.sub(r"\\(.)", r"\1", css.group(1), flags=re.S) if css else tail


def bare_locator(locator: str) -> str:
    """A locator as the code map and a run both mean it: without the frame a run found it in, and without the `page.`
    or `this.page.` a page object's code calls it on, and CSS without the `locator('…')` around it."""
    t = re.sub(r"^(?:[A-Za-z_$][\w$]*\.)+(?=getBy|locator\()", "", frame_tail(locator.strip()))
    css = re.fullmatch(r"locator\(\s*(['\"])((?:(?!\1)[^\\]|\\.)*)\1\s*\)", t, re.S)  # CSS in its call is that CSS
    return re.sub(r"\\(.)", r"\1", css.group(2), flags=re.S) if css else t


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


# ---------- a project's home ----------
def project_home(project: str | Path, create: bool = False) -> Path:
    """<PROJECTS>/<basename>-<hash8>: the home of the project folder `project` (its real path's sha256; the basename
    cut to [A-Za-z0-9._-], 40 characters, `root` when nothing is left). A path inside PROJECTS is already in a home:
    that home. create: made owner-only, refused when it is a link or no folder, or overlaps the data folder."""
    root, real = os.path.realpath(PROJECTS), os.path.realpath(project)
    inside = real.startswith(root + os.sep)
    if inside:
        home = os.path.join(root, Path(real[len(root) + 1 :]).parts[0])
    else:
        base = re.sub(r"[^A-Za-z0-9._-]", "", os.path.basename(real))[:40] or "root"
        home = os.path.join(root, f"{base}-{hashlib.sha256(os.fsencode(real)).hexdigest()[:8]}")
    if create:
        _make_home(root, home)
        if not inside and _read(os.path.join(home, PROJECT_FILE)) != real:  # its name holds a hash: the way back
            try:
                write(os.path.join(home, PROJECT_FILE), os.fsencode(real))
            except OSError as e:  # a folder in its place
                raise BadInput(f"can't record the project in {home}: {e.strerror} (move {PROJECT_FILE} away)") from e
    return Path(home)


PROJECT_FILE = ".project"  # in a home: the real path of its project, as the file system spells it (project_of)


def _read(path: str) -> str | None:
    try:
        return os.fsdecode(Path(path).read_bytes())
    except OSError:
        return None


def project_of(run: str | Path) -> Path | None:
    """The project folder of a run folder: the parent of its qa-out, or the one its home names; None when unknown. A
    record is trusted only for a folder outside the homes whose own home this is (found in review: a planted one
    named a folder in the run, and its qa-rules.md went into the brief)."""
    run = Path(os.path.realpath(run))
    if run.parent.name == "qa-out":
        return run.parent.parent
    home = home_of(run)
    named = _read(os.path.join(home, PROJECT_FILE)) if is_run_dir(run) else None
    root = os.path.realpath(PROJECTS)
    if not named or not os.path.isabs(named) or os.path.commonpath([os.path.realpath(named), root]) == root:
        return None
    return Path(named) if project_home(named) == home else None


def _make_home(root: str, home: str) -> None:
    data = os.path.realpath(DATA_DIR)
    inside = lambda p, r: os.path.commonpath([p, r]) == r
    # the guard keeps the data folder closed: no root in it (no home in it then) and no home holding it
    if inside(root, data) or inside(data, home):
        raise BadInput(f"{home} overlaps the qa-sdet data folder {data}: set QA_SDET_PROJECTS to a folder outside it")
    try:
        os.makedirs(root, mode=0o700, exist_ok=True)
        os.mkdir(home, 0o700)
    except FileExistsError:
        pass
    except OSError as e:
        raise BadInput(f"can't create the project's home {home}: {e.strerror}") from e
    if os.path.islink(home) or not os.path.isdir(home):  # a planted link must not take the project's files
        raise BadInput(f"not a folder: {home} (move it away)")


def home_of(path: str | Path) -> Path:
    """The home of the project a path belongs to: the project of its nearest qa-out folder (itself or an ancestor), else
    the path as a project folder; a path in a home is in that home (project_home)."""
    real = Path(os.path.realpath(path))
    qa_out = next((p for p in (real, *real.parents) if p.name == "qa-out"), None)
    return project_home(qa_out.parent if qa_out else real)


def is_run_dir(run: str | Path) -> bool:
    """A run folder's place: <project>/qa-out/<run> (a ticket's or a plan's) or <home>/runs/<run>."""
    run = Path(os.path.realpath(run))
    return run.parent.name == "qa-out" or (
        run.parent.name == "runs" and run.parent.parent.parent == Path(os.path.realpath(PROJECTS))
    )
