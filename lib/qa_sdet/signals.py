"""Browser signals: the request, console and response-body logs an explorer saves at its end (playwright-cli
`requests --all` / `console error --all`), triaged against the bugs and notes of its run."""

from __future__ import annotations

import functools
import json
import re
import time
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import brief_format, codemap, core, probe, results, run_folder, scrub, session, workspace

TYPE_CHECKING = False  # mypy reads it as True (pyproject always_true): typing stays out of the import path
if TYPE_CHECKING:  # NOSONAR
    from typing import Any


REQUEST_LINE = re.compile(
    r"\s*(\d+)\.\s+\[([A-Z]+)\]\s+(\S+)\s+=>\s+\[(\d{3}|FAILED)\]\s*(.*)"
)  # 3. [GET] url => [404] text
NUMBERED = re.compile(r"\s*(\d+)\.\s+\[([A-Z]+)\]\s+(\S+)")  # a request with or without its answer yet
SIGNALS_SHOWN = 15
CONSOLE_ID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b|\b[0-9a-f]{16,}\b|\d+")
STATIC_FILE = re.compile(r"\.(js|mjs|css|map|png|jpe?g|gif|svg|ico|webp|woff2?|ttf|eot|html?)$", re.I)  # .json stays


IDS_NOTE = re.compile(r" \(\d+ ids, e\.g\. \S+\)$")  # a request signal on several records: how many, and one of them
FINDING_WORDS = 6  # of a body finding, what the baseline keys: its kind, and an error body's first words


def _finding_kinds(notes):
    """The body findings of a signal's `[a; b]` notes as the baseline keys them: each one's first FINDING_WORDS words,
    ids made generic, each once."""
    kinds = []
    for x in notes.split("; "):
        kind = " ".join(re.sub(CONSOLE_ID, "N", x).split()[:FINDING_WORDS])
        if kind and kind not in kinds:
            kinds.append(kind)
    return "; ".join(kinds)


def signal_key(key):
    """(kind, key) of a triage signal as the baseline keeps it: request ids and console numbers made generic, so one error
    seen on record 7 and record 12 is one row (a signal on several records is keyed so already: the ids it covers left
    out); None for a request loop (a per-visit count). FAILED requests keep their error code (`net::ERR_*`) so ignoring
    ERR_ABORTED never hides ERR_CONNECTION_REFUSED; any other keeps the kinds of its body findings (_finding_kinds) so
    ignoring a plain 500 never hides a leak in its body, nor one GraphQL error body another (#210). A row from before
    that has none: it matches the plain failure it was made from."""
    if key.startswith("console: "):  # a UUID or hex id as a whole: its digits alone left a new key on every record
        return "console", "console: " + re.sub(CONSOLE_ID, "N", key[len("console: ") :])[:200]
    m = re.fullmatch(r"([A-Z]+) (\S+) → (\S+)(.*)", IDS_NOTE.sub("", key))
    if not m:  # a request loop's key has no →: a times sign in a server's message stays a request's signal
        return None
    method, path, status, rest = m.groups()
    if status == "FAILED":
        reason = re.sub(r"\s*\[.*$", "", rest).strip()
        tail = f" {reason}" if reason else ""
    else:
        notes = re.fullmatch(r"\s*\[(.*)\]\s*", rest)
        kinds = _finding_kinds(notes.group(1)) if notes else ""
        tail = f" [{kinds}]" if kinds else ""
    return "request", f"{method} {core.mask_ids(path) or path} {status}{tail}"


@core.record
class Triage:
    """What triage_signals read in a page's request and console logs and bodies file."""

    app: list[tuple[str, int, str | None]]  # (signal, count, first request index or None) no bug explains
    third_party: int  # failed requests to hosts outside allowedHosts: only counted
    suspect_200: list[tuple[str, str]]  # (call, index): 2xx calls whose body nobody read and the log can't show
    unchecked: list[tuple[str, str, str]]  # (index, method, path) of every call whose body nobody has read yet
    writes: list[tuple[str, int]]  # (call, count) of the app calls that change data
    changing: list[tuple[str, int]]  # the writes that can have changed data (not refused; api-probe's too)
    telemetry: list[tuple[str, int]]  # the page's own OpenTelemetry exports
    unread_rpc: int  # the GraphQL and RPC calls nobody read
    observed: frozenset[tuple[str, str, str]]  # (method, path shape, status class) of every app call, api-probe's too


def _numbered(text):
    """{request number: ((method, url), its line)} of a request list."""
    return {int(m.group(1)): (m.group(2, 3), x) for x in text.splitlines() if (m := NUMBERED.match(x))}


def merged_requests(old, new):
    """The request log to save: the browser's list as it prints it now (`new`), after the lines of the log saved before
    (`old`) that the list no longer has. The browser tool lists only the last 200 requests from before a navigation,
    so on a long run the first calls fall off its list (found live: a log that began in the middle of its run). A
    list that numbers a request another way, or starts below the log's last number without sharing one, is another
    list (a restarted browser, another tab): it replaces the log, as its numbers are not the log's."""
    was, now = _numbered(old), _numbered(new)
    shared = was.keys() & now.keys()
    if any(was[i][0] != now[i][0] for i in shared) or (was and now and not shared and min(now) <= max(was)):
        return new
    return "".join(f"{was[i][1]}\n" for i in sorted(was.keys() - now.keys())) + new


def _names_request(named, method, path):
    """Whether lower-cased text names a call by method and path: 'POST /api/zones' or 'POST http://host/api/zones'.
    A path alone (the run's own target, a passing note's 'GET /api/zones') explains no other call failing there.
    A draft naming the record placeholder ('GET /api/zones/:id') names the call on a record ('/api/zones/42'); one
    naming a GraphQL operation ('POST /graphql#SaveNote') names no call body-check never named ('POST /graphql')."""
    paths = {path.lower(), core.mask_ids(path).lower() or path.lower()}
    return any(
        re.search(rf"\b{re.escape(method.lower())}\s+(?:https?://[^/\s]+)?{re.escape(p)}(?![\w/.#-])", named)
        for p in paths
    )


READ_ONLY = re.compile(r"^[ \t]*read-only:([^\n]*)", re.I | re.M)  # a notes line: `Read-only: POST /api/search, …`


def read_only_calls(notes):
    """{(METHOD, path)} of the write calls a run's `notes` names, on a line of its own, as calls that changed nothing
    (references/run-json.md: `Read-only: POST /api/search, POST /api/client-log`), each path as the request log keys its
    calls (no host or query, record ids masked) in lower case. A call named in other words is not one."""
    out = set()
    for m in READ_ONLY.finditer(core.as_text(notes)):
        for item in re.split(r"[,;]", m.group(1)):
            words = item.split()
            if len(words) < 2 or words[0].upper() not in probe.API_WRITES:
                continue
            try:
                path = urlsplit(words[1]).path or words[1]
            except ValueError:  # an odd host such as an unclosed [IPv6
                path = words[1]
            out.add((words[0].upper(), (core.mask_ids(path) or path).lower()))
    return out


STORM_CALLS = 5  # the same call this often in one page visit: a fetch loop, likely
SUSPECT_200_SHOWN = 3  # calls triage names for a response-body check: each one costs a browser command
# `qa-mem body-check --all`: the bodies one Bash call reads, well inside its two-minute limit
SWEEP_CALLS, SWEEP_SECONDS, SWEEP_CALL_SECONDS, SWEEP_WORKERS = 30, 60, 15, 6
FAILED_COUNTS = ("failed", "failedCount", "failureCount", "failures", "errorCount")
GQL_NAME = probe.GQL_NAME  # a GraphQL operation name: it goes into a signal's key
GQL_ANSWER = {"data", "errors", "extensions"}  # the keys of one GraphQL answer
RPC_PATH = re.compile(r"graphql|/gql(?:/|$)|/(?:t|json-?|xml-?)?rpc(?:/|$)", re.I)
TELEMETRY_PATH = re.compile(r"/v1/(?:traces|metrics|logs)$")  # an OpenTelemetry export: the page reporting on itself
API_PATH = re.compile(
    r"/api(?:/|$)|graphql|/gql(?:/|$)|/(?:t|json-?|xml-?)?rpc(?:/|$)|\.json$|/v\d+/", re.I
)  # where a 200 HTML page is wrong
_NOT_A_URL = (
    r"(?<![:/\w])"  # a browser stack frame is the app's own JS (http://host/main.js:10); a server frame has a file path
)
LEAKS = (  # what a server must never show a client: (label, pattern)
    (
        "stack trace",
        re.compile(
            r"Traceback \(most recent call last\)|\bNullPointerException\b|\bNullReferenceException\b|\bException in thread\b"
            r"|\bat\s+[^\n(]*\(?" + _NOT_A_URL + r"(?:/|[A-Za-z]:\\)[^\s:)]+\.(?:js|ts|java|cs|py|rb|php|go):\d+"
            r"|\bat \S+ in \S+\.cs:line \d+"
        ),
    ),
    (
        "SQL error",
        re.compile(
            r"\bSQLSTATE\b|\bORA-\d{4,5}\b|syntax error at or near|\bPG::\w+|SequelizeDatabaseError|error in your SQL syntax"
            r"|\bsqlite3?\.OperationalError|\bpsycopg2\.\w+|(?:column|relation) \S+ does not exist",
            re.I,
        ),
    ),
    (
        "framework debug page",
        re.compile(
            r"Whitelabel Error Page|you have DEBUG = True|Server Error in '[^']*' Application|Werkzeug Debugger"
            r"|Whoops, looks like something went wrong|ActionController::RoutingError|Django Version:",
            re.I,
        ),
    ),
)


def _err_text(e):
    """The message inside an error value (`"x"`, `[{"message": "x"}]`, `{"detail": "x"}`), at most 80 characters."""
    if isinstance(e, list):
        e = e[0] if e else ""
    if isinstance(e, dict):
        e = next(
            (e[k] for k in ("message", "detail", "title", "error", "code") if e.get(k)),
            json.dumps(e, ensure_ascii=False),
        )
    return "" if isinstance(e, bool) else core.short(scrub.redact(" ".join(str(e).split())), 80)


def _partial_failure(v, where=""):
    """The label of a batch write that says some of its items failed (`failed: 1`, an item with `ok` false), or None."""
    for k in FAILED_COUNTS:
        if type(v.get(k)) is int and v[k] > 0:  # a whole number: `failed: true` and a list are something else
            return f"partial failure: {where}{k} {v[k]}"
    for k in ("results", "items"):
        rows = v[k] if isinstance(v.get(k), list) else []
        bad = [x for x in rows if isinstance(x, dict) and (x.get("ok") is False or x.get("success") is False)]
        if bad:
            m = _err_text(next((bad[0][f] for f in ("reason", "message", "error", "detail") if bad[0].get(f)), ""))
            return f"partial failure: {where}{k}: {len(bad)} of {len(rows)} failed" + (f": {m}" if m else "")
    return None


def body_verdict(text, path="", status=200, write=False):
    """What is wrong with one response body, as short labels ([] when nothing): a leak signature (stack trace, SQL error,
    framework debug page) in any status; on a 2xx also a JSON error envelope (`error`, `errors`, GraphQL `errors`,
    `success`/`ok` false, `status` "error"), a GraphQL mutation's own failure (`data.<field>.userErrors`, or
    `data.<field>.errors` beside nothing else: a record with an `errors` column is data) and, on an API-looking path, an
    HTML page (a login redirect, a proxy page). write: the call changes data, so a batch result with failed items is a
    partial failure (in a read, `failed: 3` is a count the page shows). A 4xx or 5xx that says so in JSON is the right
    answer, so only its leaks count. A batched GraphQL call's list of answers is read answer by answer."""
    text = str(text or "")[:200_000].removeprefix("\ufeff")  # a UTF-8 BOM: the browser's JSON reader skips it too
    out = []
    if 200 <= status < 300:
        try:
            v = json.loads(text)
        except (ValueError, RecursionError):
            v = None
        # a batched GraphQL call (Apollo's BatchHttpLink) answers with a list of GraphQL answers, one per operation
        batch = isinstance(v, list) and all(isinstance(x, dict) and x and x.keys() <= GQL_ANSWER for x in v)
        for answer in v[:10] if batch else [v]:
            out += [x for x in _envelope(answer, write) if x not in out]
        if re.match(r"\s*<(?:!doctype html|html)\b", text, re.I) and API_PATH.search(path):
            out.append("HTML on an API endpoint")
    out += [f"leak: {label}" for label, rx in LEAKS if rx.search(text)]
    return out


def _envelope(v, write):
    """body_verdict's labels of one JSON answer: its error envelope, a GraphQL mutation's own failure and, in a write,
    a partial failure ([] for anything but an object)."""
    out = []
    if not isinstance(v, dict):
        return []
    for k in ("errors", "error"):
        if v.get(k):
            out.append(f"error body: {k}" + (f": {m}" if (m := _err_text(v[k])) else ""))
            break
    else:
        flag = next((k for k in ("success", "ok") if v.get(k) is False), None)
        if flag or str(v.get("status")).lower() in ("error", "fail", "failed", "failure"):
            m = _err_text(next((v[k] for k in ("message", "detail", "error_description", "reason") if v.get(k)), ""))
            out.append(
                f"error body: {flag + ' false' if flag else 'status ' + str(v['status']).lower()}"
                + (f": {m}" if m else "")
            )
    data = v["data"] if isinstance(v.get("data"), dict) else {}
    fields = [(f"data.{k}.", f) for k, f in list(data.items())[:20] if isinstance(f, dict)]
    for where, f in fields:
        alone = not any(x for k, x in f.items() if k not in ("errors", "__typename"))
        key = "userErrors" if f.get("userErrors") else "errors" if f.get("errors") and alone else None
        if key:
            out.append(f"error body: {where}{key}" + (f": {m}" if (m := _err_text(f[key])) else ""))
    if write:
        out += [x for x in (_partial_failure(o, where) for where, o in [("", v), *fields]) if x]
    return out


def signal_severity(key):
    """'severe' (a 5xx, a failed request, a 200 with an error body, a leak signature), 'client' (a 4xx) or 'other'
    (a request loop, a console error, a request the page itself cancelled: net::ERR_ABORTED on a navigation or an
    AbortController) for a triage key, with or without the [NEW] / (seen in N runs) marks."""
    if "[leak:" in key or re.search(r"→ (?:5\d\d|FAILED(?! net::ERR_ABORTED\b))\b|→ 2\d\d \[", key):
        return "severe"
    return "client" if re.search(r"→ 4\d\d\b", key) else "other"


def _bodies_file(run_dir, slug):
    v, _ = run_folder.read(run_folder.browser_file(run_dir, slug, "bodies"))
    return v if isinstance(v, dict) else {}


def _bodies(raw):
    """{request number: [finding]} qa-mem body-check recorded in the page's bodies file (_bodies_file)."""
    return {
        str(k): [scrub.redact(str(f)) for f in fs if isinstance(f, str)]
        for k, fs in raw.items()
        if isinstance(fs, list)
    }


def _body_gone(raw):
    """The request numbers whose body the browser no longer held when body-check asked (the file's `gone`): not
    judged, and nothing more to read."""
    v = raw.get("gone")
    return {str(x) for x in v} if isinstance(v, list) else set()


def _body_ops(raw):
    """{request number: GraphQL operation name} of the calls `qa-mem body-check --all` checked (the file's `ops`)."""
    v = raw.get("ops")
    return (
        {str(k): n for k, n in v.items() if isinstance(n, str) and GQL_NAME.fullmatch(n)} if isinstance(v, dict) else {}
    )


def _body_kinds(raw):
    """{request number: "mutation" | "query" | "unknown"} of the RPC calls whose request `qa-mem body-check` read (the
    file's `kinds`): the log shows neither a call's operation nor whether it writes."""
    v = raw.get("kinds")
    return {str(k): x for k, x in v.items() if x in ("mutation", "query", "unknown")} if isinstance(v, dict) else {}


def _log_lines(run_dir, slug, log=None):
    """{request number: its REQUEST_LINE match} of the page's request log (`log`: its text, read already), the first
    line of each number."""
    lines: dict[str, Any] = {}
    text = results.read_text(run_folder.browser_file(run_dir, slug, "requests")) if log is None else log
    for m in map(REQUEST_LINE.fullmatch, text.splitlines()):
        if m:
            lines.setdefault(m.group(1), m)
    return lines


@core.record
class Held:
    """A page's request log and bodies file, each read once for a run of body checks (a sweep reads dozens)."""

    run: Path  # the run folder
    slug: str  # the page's slug: its request log and bodies file
    lines: dict  # {request number: its REQUEST_LINE match} (_log_lines)
    raw: dict  # the bodies file as read (_bodies_file), then as last recorded
    defer: bool = False  # a sweep's: each verdict stays in raw, and the sweep saves them once (_flush_bodies)
    dirty: bool = False  # raw holds a verdict not saved yet


def held(run_dir: Path, slug: str, log: str | None = None) -> Held:
    return Held(run=run_dir, slug=slug, lines=_log_lines(run_dir, slug, log), raw=_bodies_file(run_dir, slug))


def check_body(run_dir, slug, index, text: str | None, op="", mutation: bool | None = None, files: Held | None = None):
    """Judge the body of request `index` (the number `requests` printed) and record the verdict, clean or not, in
    the page's bodies file for triage_signals. The method, path and status come from its request log when it
    has the request. op, mutation: the GraphQL operation's name and whether it writes, when the caller read the request
    (every operation shares one method and path, so the name tells them apart; mutation None: nobody read it). An empty body of a 2xx that should
    have one is not judged: the browser drops a response's body when the page navigates, so empty says nothing. It is
    recorded as gone, never as clean; so is a request the browser lists no more (text None). files: the log and the
    bodies file as a sweep holds them (None: read them now). Returns (what it was, findings), findings None when there
    was no body."""
    h = files or held(Path(run_dir), slug)
    line = h.lines.get(index)
    path, status = "", 200
    if line:
        try:
            path = urlsplit(line.group(3)).path
        except ValueError:
            pass
        status = int(line.group(4)) if line.group(4).isdigit() else 0
    if mutation is None:  # nobody read the request just now: an earlier `body-check --all` may have
        mutation = {"mutation": True, "query": False}.get(_body_kinds(h.raw).get(index, ""))
    is_rpc = bool(RPC_PATH.search(path))
    is_write_method = line is not None and line.group(2) in probe.API_WRITES
    rpc_unknown = is_rpc and mutation is None and is_write_method
    write = (bool(mutation) or rpc_unknown) if is_rpc else is_write_method
    no_body = text is None or (not text.strip() and 200 <= status < 300 and status not in (204, 205))
    findings = None if no_body else [scrub.redact(f) for f in body_verdict(text, path, status, write)]
    names = _record(
        h, index, op, mutation, findings, gone=findings is None, unknown=rpc_unknown and findings is not None
    )
    shown = path + (f"#{names[index]}" if index in names else "")
    return (f"{line.group(2)} {shown} → {line.group(4)}" if line else ""), findings


def _record(h: Held, index, op="", mutation: bool | None = None, findings=None, gone=False, unknown=False):
    """Write to the page's bodies file what is known of request `index`: the findings of a body that was judged, or
    that its body was gone, and its GraphQL operation's name and kind when its request was read. Neither findings nor
    gone: the answer could not be read, and what the request said is kept (found live: a create mutation with no name
    in its run's log). `unknown`: a non-GraphQL RPC write (PostgREST /rpc/, tRPC, JSON-RPC, multipart GraphQL) whose
    kind cannot be read as a GraphQL query; recorded as 'unknown' so triage counts it as a write. h.raw becomes what is
    recorded, saved at once (_flush_bodies), or by the sweep that defers it. Returns {request number: operation name}."""
    recorded: dict[str, Any] = _bodies(h.raw)
    names, lost, kinds = _body_ops(h.raw), _body_gone(h.raw), _body_kinds(h.raw)
    if gone:
        lost.add(index)
    elif findings is not None:
        recorded[index] = findings
    if GQL_NAME.fullmatch(op):
        names[index] = op
    if mutation is not None:
        kinds[index] = "mutation" if mutation else "query"
    elif unknown and index not in kinds:
        kinds[index] = "unknown"
    if names:
        recorded["ops"] = names
    if kinds:
        recorded["kinds"] = kinds
    if lost:
        recorded["gone"] = sorted(lost, key=lambda x: (len(x), x))
    h.raw, h.dirty = recorded, True
    if not h.defer:
        _flush_bodies(h)
    return names


def _flush_bodies(h: Held) -> None:
    """Save h.raw as the page's bodies file, through a fresh temp file (core.write: a fixed temp name was written
    through a link planted under it)."""
    core.write(run_folder.browser_file(h.run, h.slug, "bodies"), json.dumps(h.raw, ensure_ascii=False))
    h.dirty = False


_gql_operation = probe.gql_operation
_url_operation = probe.url_gql_operation


def credential_request(run_dir, slug, index):
    """Whether request `index` of the page's request log is a credential call (probe.credential_call), by its path, the
    GraphQL operation `body-check --all` recorded or the one its URL names. A request the log lacks is none."""
    line = _log_lines(run_dir, slug).get(index)
    if line is None:
        return False
    try:
        path = urlsplit(line.group(3)).path
    except ValueError:
        return False
    ops = (_body_ops(_bodies_file(run_dir, slug)).get(index, ""), _url_operation(line.group(3))[0])
    return any(probe.credential_call(path, op) for op in ops)


def _saved_body(text, seen: set[Path] | None = None):
    """A response body as text: playwright-cli saves a binary one to .playwright-cli/response-*.<ext> and prints the
    path instead, so that file is removed and the body is '' (nothing to read). `seen`: distinct paths already unlinked
    in this sweep (concurrent binary responses in the same millisecond can share one path)."""
    p = Path(text.strip()) if re.fullmatch(r"\S*\.playwright-cli[/\\]response-[^/\\\s]+", text.strip()) else None
    if p is None:
        return text
    if seen is None or p not in seen:
        if seen is not None:
            seen.add(p)
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    return ""


def sweep_bodies(run_dir, slug, seconds=SWEEP_SECONDS, triaged=None):
    """`qa-mem body-check <run-folder> --slug <slug> --all`: with the browser still open, save its request list as
    the page's request log (merged_requests: the calls an earlier save listed stay), then read the body of every
    call triage would name (triage_signals'
    `unchecked`: GraphQL and RPC calls, writes, then failed calls; never a sign-in path) and record each verdict, at
    most SWEEP_CALLS in `seconds`. A GraphQL call's request body is read first for its operation name and kind, and
    is never stored; an operation named like a sign-in or a profile call is settled without reading its answer. A body
    the browser no longer holds (the page navigated since the call) is counted as gone, never as clean: run this before
    a reload.
    `triaged`: a triage of the page's files made already (teardown's owed), taken while the request log stays as it
    was. The log is read once.
    Returns {"checked": [(request number, what it was, findings)], "gone": n, "unread": n, "why": the first reason one
    could not be read, "left": calls past the cap, "left_calls": each of them, "#<n> METHOD /path"}."""

    log = run_folder.browser_file(run_dir, slug, "requests")
    was = results.read_text(log)
    ok, listed = session.pw(["requests", "--all"], SWEEP_CALL_SECONDS)
    asked = {str(i) for i in _numbered(listed)} if ok else None  # the requests the browser can still be asked about
    text = merged_requests(was, listed) if ok else was
    if ok:
        core.write(log, text)
    elif not log.is_file():
        raise core.BadInput(
            f"body-check --all: the browser isn't open and there is no {log} ({core.short(' '.join(listed.split()), 120)})"
        )
    # a triage of the log as it was holds while the list added nothing to it: its `unchecked` reads no run file
    same = triaged is not None and text == was
    todo = (triaged if same else _scan(run_dir, slug, log=text)).unchecked
    h = held(Path(run_dir), slug, text)  # the verdicts are saved once, at the end (a cut sweep keeps what it read)
    h.defer = True
    try:
        return _sweep(run_dir, slug, h, todo, (asked, time.monotonic() + seconds))
    finally:
        if h.dirty:
            _flush_bodies(h)


CONSOLE_SECONDS = 60


def save_signals(run_dir: Path, slug: str, triaged: Triage | None = None) -> list[str]:
    """The browser's console errors and its requests in the page's console and request logs, with every body
    triage would name read (sweep_bodies; `triaged`: its): `finish`'s, and teardown's for an explorer that never closed
    its run. No browser: what an earlier save kept stays, else empty files. The lines to print: bodies still
    unread."""
    console = run_folder.browser_file(run_dir, slug, "console")
    ok, said = session.pw(["console", "error", "--all"], CONSOLE_SECONDS)
    if ok or not console.is_file():
        core.write(console, said if ok else "")
    try:
        r = sweep_bodies(run_dir, slug, triaged=triaged)
    except core.BadInput:  # no browser and no request list: nothing was sent that it could show
        core.write(run_folder.browser_file(run_dir, slug, "requests"), "")
        return []
    return (
        [f"- {r['left']} call bodies not read yet: run `qa-mem finish` again while the browser is open"]
        if r["left"]
        else []
    )


def _sweep_one(index: str, path: str, url: str, deadline: float | None) -> tuple[str, str, bool | None, str]:
    """Read one call's request and response bodies from the browser (no shared-state mutation, no file unlink).
    Returns (status, op, mutation, raw_body): status is 'skipped' when `deadline` expired before starting, 'ok' when
    settled unread (credential operation) or response-body succeeded, or 'unread' when response-body failed."""
    if deadline is not None and time.monotonic() >= deadline:
        return "skipped", "", None, ""
    timeout = lambda: (
        SWEEP_CALL_SECONDS if deadline is None else max(1.0, min(SWEEP_CALL_SECONDS, deadline - time.monotonic()))
    )
    op: str = ""
    mutation: bool | None = None
    body: str = "{}"  # (a sign-in or profile operation is settled as an empty answer, unread)
    if RPC_PATH.search(path):
        ok, sent = session.pw(["--raw", "request-body", index], timeout())
        op, mutation = _gql_operation(sent) if ok else ("", None)
        said, kind = (
            _url_operation(url) if url and (not op or mutation is None) else ("", None)
        )  # a GET: the URL says it
        op, mutation = op or said, kind if mutation is None else mutation
    if not probe.credential_call(path, op):
        ok, body = session.pw(["--raw", "response-body", index], timeout())
        if not ok:
            return "unread", op, mutation, body
    return "ok", op, mutation, body


def _fetch_live(live: list[tuple[int, str, str, str]], deadline: float) -> dict[int, tuple[str, str, bool | None, str]]:
    """Read live calls concurrently (bounded by SWEEP_WORKERS); cancel unstarted work once `deadline` expires and wait
    for already-running workers to settle before returning so main-thread binary cleanup never races."""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    session.pw_argv([])  # finds the client once, before the workers each look for it
    pool = ThreadPoolExecutor(max_workers=min(SWEEP_WORKERS, len(live)))
    futures = {pool.submit(_sweep_one, index, path, url, deadline): pos for pos, index, path, url in live}
    pending = set(futures)
    out: dict[int, tuple[str, str, bool | None, str]] = {}
    try:
        while pending:
            left = deadline - time.monotonic()
            if left <= 0:
                for f in list(pending):
                    if f.cancel():
                        out[futures[f]] = ("skipped", "", None, "")
                        pending.discard(f)
                for f in pending:
                    out[futures[f]] = f.result()
                break
            done_futs, pending = wait(pending, timeout=left, return_when=FIRST_COMPLETED)
            for f in done_futs:
                out[futures[f]] = f.result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return out


def _sweep(run_dir, slug, h: Held, todo, limits):
    """sweep_bodies' reads, its verdicts recorded through h. limits: (the requests the browser can still be asked
    about, or None; the time the sweep stops at)."""
    asked, deadline = limits
    checked, gone, unread, why = [], 0, 0, ""
    if not todo or time.monotonic() >= deadline:
        left_calls = [f"#{i} {method} {path}" for i, method, path in todo]
        return {
            "checked": checked,
            "gone": gone,
            "unread": unread,
            "why": why,
            "left": len(left_calls),
            "left_calls": left_calls,
        }
    batch = todo[:SWEEP_CALLS]
    live = [
        (pos, index, path, line.group(3) if (line := h.lines.get(index)) else "")
        for pos, (index, _method, path) in enumerate(batch)
        if asked is None or index in asked
    ]
    fetched = (
        {pos: _sweep_one(index, path, url, deadline) for pos, index, path, url in live}
        if len(live) <= 1 or SWEEP_WORKERS <= 1
        else _fetch_live(live, deadline)
    )
    cleaned: set[Path] = set()
    skipped: list[tuple[str, str, str]] = []
    try:
        for pos, item in enumerate(batch):
            index, _method, _path = item
            if pos not in fetched:  # the log's alone by now: no body is left to read
                check_body(run_dir, slug, index, None, files=h)
                gone += 1
                continue
            status, op, mutation, raw_body = fetched[pos]
            if status == "skipped":
                skipped.append(item)
                continue
            if status == "unread":  # the browser dropped the request, or it is closed: the call stays a suspect
                unread, why = unread + 1, why or core.short(" ".join(raw_body.split()), 120)
                if op or mutation is not None:  # what its request said is known all the same
                    _record(h, index, op, mutation)
                continue
            # a binary body was saved to a file: nothing to read in it, and not a body that is gone
            body = raw_body if _saved_body(raw_body, cleaned) == raw_body else "{}"
            what, findings = check_body(run_dir, slug, index, body[:200_000], op, mutation, h)
            if findings is None:
                gone += 1
            else:
                checked.append((index, what, findings))
    except BaseException:
        for status, _, _, raw_body in fetched.values():
            if status == "ok":
                _saved_body(raw_body, cleaned)
        raise
    left_calls = [f"#{i} {method} {path}" for i, method, path in (*skipped, *todo[SWEEP_CALLS:])]
    return {
        "checked": checked,
        "gone": gone,
        "unread": unread,
        "why": why,
        "left": len(left_calls),
        "left_calls": left_calls,
    }


def _sent_url(url):
    """A URL as one text however it was written: the browser logs the URL it sent, its host in lower case, a default port
    left out, spaces and non-ASCII %-escaped, no fragment; `qa-mem api-probe` notes the URL as it was given."""
    try:
        u = urlsplit(url)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return url
    host = f"[{host}]" if ":" in host else host
    port = "" if port in (None, {"http": 80, "https": 443}.get(u.scheme.lower())) else f":{port}"
    return f"{u.scheme.lower()}://{host}{port}{unquote(u.path) or '/'}" + (f"?{unquote(u.query)}" if u.query else "")


def _probes(run_dir, slug):
    """The requests `qa-mem api-probe` sent in this run (Counter of (method, url, status)), and the URLs of those that
    failed."""
    probes: Counter[tuple[str, str, str]] = Counter()
    probe_failed: set[str] = set()
    for line in results.read_text(run_folder.browser_file(run_dir, slug, "probes")).splitlines():
        try:
            p = json.loads(line)
            method, url, status = str(p["method"]), _sent_url(_safe(str(p["url"]))), str(p["status"])
        except (ValueError, KeyError, TypeError):
            continue
        probes[(method, url, status)] += 1
        if status == "FAILED":  # the console names these too, as the browser sent them
            probe_failed.add(url)
    return probes, probe_failed


CONSOLE_SOURCE = re.compile(r"\s+@\s+(\S*)$")  # the end of a [LEVEL] message: " @ <source>:<line>"


def console_errors(text):
    """[(message, source)] of the errors in a console log as playwright-cli prints it (`console error --all`), in order:
    a [ERROR] message's first line without its " @ <source>:<line>" end (the source is on the line that ends the
    message), and a page error (an uncaught exception, no [LEVEL]) with its first stack line as its source ("" when
    none follows). Never a "Failed to load resource" line (the request log has those), another level, a header, a blank
    line or a stack line."""
    out = []
    more, open_ = False, None  # a [LEVEL] message's text runs over several lines, up to its source (React's warnings)
    for line in text.splitlines():
        level = re.match(r"\[(\w+)\]\s*", line)  # a page error (uncaught exception) has no [LEVEL]
        end = CONSOLE_SOURCE.search(line)
        if more and not level:
            more = not end
            if end and open_ is not None:
                out[open_][1], open_ = end.group(1), None
            continue
        more = bool(level) and not end
        if line[:1].isspace() and line.strip():  # a stack line: the first one after a page error is where it came from
            if open_ is not None and not out[open_][1]:
                out[open_][1] = line.strip()
            open_ = None
            continue
        open_ = None
        if not line.strip() or line.startswith(("###", "Total messages:", "Returning ")):
            continue  # blank, headers
        msg = CONSOLE_SOURCE.sub("", line[level.end() :] if level else line).strip()
        if msg and not msg.startswith("Failed to load resource:") and (not level or level.group(1).upper() == "ERROR"):
            out.append([msg, end.group(1) if end else ""])
            open_ = len(out) - 1 if (more or not level) else None
    return [(msg, source) for msg, source in out]


def _redacted(text):
    """A signal log's text as triage reads it: secrets masked as the file scrub masks a log (scrub.redact_evidence
    already runs redact and redact_json_text), so a triage made before the scrub shows none."""
    return scrub.redact_evidence(text)


_safe = functools.lru_cache(maxsize=4096)(_redacted)  # what triage shows of a log: its few shapes, redacted once each


def _console_errors(run_dir, slug, probe_failed, found):
    """Counts the console errors of the run in `found`; one that names a failed probe's URL is the explorer's own.
    Messages that differ only by an id (as signal_key masks them) are one signal, its first message (#209).
    Parse before redacting so line-ending redactions (Set-Cookie, Authorization) never swallow ` @ <source>` (#124)."""
    first: dict[str, str] = {}  # {a message with its ids made generic: the first message so}
    for raw_msg, _ in console_errors(results.read_text(run_folder.browser_file(run_dir, slug, "console"))):
        msg = _redacted(raw_msg)
        if any(url in unquote(msg) for url in probe_failed):  # a probe the browser refused (CORS): its own error
            continue
        leaks = "".join(
            f" [leak: {label}]" for label, rx in LEAKS if rx.search(msg)
        )  # the server's own words in the page
        key = first.setdefault(re.sub(CONSOLE_ID, "N", f"{msg}{leaks}"), f"console: {msg}{leaks}")
        found.setdefault(key, [msg[:60], 0, None])[1] += 1


def _observed(method, shape, code, op):
    """The observed_endpoints rows of one logged call of the app's hosts (`shape`: its path with ids masked, '' for
    none): (method, path shape, status class), and a GraphQL or RPC call whose operation `qa-mem body-check` read as
    `/graphql#savenote` too; none for a static file, an odd method or a 1xx. Never a query string or a body."""
    klass = "failed" if code == "FAILED" else f"{code[0]}xx"
    if not shape or STATIC_FILE.search(shape) or method not in codemap.HTTP_METHODS.split("|") or klass[0] == "1":
        return []
    shape = _safe(shape)
    rows = [(method, shape, klass)]
    if op and codemap.is_multiplex_endpoint(shape.strip("/").lower()):
        rows.append((method, f"{shape}#{op.lower()}", klass))
    return rows


_PARSED: list[Any] = [None, []]  # the request log parsed last and its calls: the sweep's and finish's one log (#212)


def _calls(text):
    """[(index, method, url, code, status text, path, whether urlsplit read the URL, path with ids masked ('' for
    none))] of the calls in a request log, as written: what triage shows of them it redacts (_safe), never the whole
    log (#212: 12 s of a 20 MB log, twice a finish). The log parsed last is kept."""
    if _PARSED[0] == text:
        return _PARSED[1]
    out, masked = [], {}
    for m in map(REQUEST_LINE.fullmatch, text.splitlines()):
        if not m:
            continue
        index, method, url, code, said = m.groups()
        try:
            path, parsed = urlsplit(url).path or url, True
        except ValueError:  # an odd host such as an unclosed [IPv6
            path, parsed = url, False
        if (shape := masked.get(path)) is None:
            shape = masked[path] = core.mask_ids(path)
        out.append((index, method, url, code, said, path, parsed, shape))
    _PARSED[:] = [text, out]
    return out


HTTP_HEAD = re.compile(r"https?://[^/?#]*", re.I)  # an http(s) URL's scheme and host, all url_allowed reads of it


def _outside(url, hosts, seen):
    """Whether a logged call went to a host outside allowedHosts (`hosts`; empty: every host is the app's). Its answer
    is kept in `seen` by the URL's scheme and host, all url_allowed reads of one with no backslash."""
    m = HTTP_HEAD.match(url) if hosts else None
    if m is None:
        return False
    if "\\" in url:
        return not core.url_allowed(url, hosts)
    head = m.group()
    if head not in seen:
        seen[head] = not core.url_allowed(head, hosts)
    return seen[head]


@core.record
class _Scan:
    """What triage_signals reads of a page's logs and bodies file before the run says what it explains: all the body
    sweep needs (its `unchecked`): the sweep makes no triage of its own (#212)."""

    found: dict[str, list[Any]]  # {signal: [(method, call) or console text a run names it by, count, index or None]}
    third_party: int  # Triage's
    seen_2xx: list[tuple[str, str, str, str, str]]  # (method, path, shape, index, op) of each 2xx nobody checked
    checked_shapes: set[tuple[str, str]]  # (method, shape) of the calls body-check read (no GraphQL or RPC call)
    unchecked: list[tuple[str, str, str]]  # Triage's
    writes: list[tuple[str, int]]  # Triage's
    changing: list[tuple[str, int]]  # Triage's
    telemetry: list[tuple[str, int]]  # Triage's
    unread_rpc: int  # Triage's
    observed: frozenset[tuple[str, str, str]]  # Triage's


def _counted(calls: dict[str, int]) -> list[tuple[str, int]]:
    """[(call, count)] of {call as logged: count}, each call redacted: two the redaction makes one are added up."""
    out: dict[str, int] = {}
    for call, n in calls.items():
        out[_safe(call)] = out.get(_safe(call), 0) + n
    return list(out.items())


def _grouped(groups):
    """The `found` of the failing calls and the 2xx with a body finding (_scan's `groups`): one signal per call shape,
    status and (a 2xx's) findings (#209). A shape on several records is keyed by its masked path, with how many ids it
    covers and one of them: the request its index reads, the first whose body showed a finding, so the explorer can
    repeat it. On one record it is keyed by its own path, as always."""
    found: dict[str, list[Any]] = {}
    for (method, shape, status, own), (n, index, example, paths, union) in groups.items():
        notes = own if own is not None else (f" [{'; '.join(union)}]" if union else "")
        many = f" ({len(paths)} ids, e.g. {_safe(example)})" if len(paths) > 1 else ""
        key = _safe(f"{method} {shape if many else example} → {status}") + notes + many
        if key in found:  # two calls the redaction made one
            found[key][1] += n
        else:
            found[key] = [(method, _safe(example)), n, index]
    return found


def _scan(run_dir, slug, hosts=None, log=None) -> _Scan:
    """_Scan of the page's files: triage_signals', and the body sweep's (`unchecked`). hosts, log: triage_signals'."""
    hosts = core.allowed_hosts(core.config()) if hosts is None else hosts
    raw = _bodies_file(run_dir, slug)
    checked, names, gone, kinds = _bodies(raw), _body_ops(raw), _body_gone(raw), _body_kinds(raw)
    probes, probe_failed = _probes(run_dir, slug)
    probed = {(method, status) for method, _, status in probes}
    text = results.read_text(run_folder.browser_file(run_dir, slug, "requests")) if log is None else log
    groups: dict[tuple[str, str, str, str | None], list[Any]] = {}  # failing calls by shape and status: _grouped
    loops: dict[tuple[str, str, str], list[Any]] = {}  # GETs by shape and query: [count, first index]
    writes: dict[str, int] = {}
    changing: dict[str, int] = {}
    telemetry: dict[str, int] = {}
    todo: dict[Any, tuple[int, str, str, str]] = {}  # the bodies to read: one per shape and status (#209)
    settled: set[tuple[str, str, str]] = set()  # the shapes and statuses one of whose bodies was read or gone
    seen_2xx, checked_shapes, observed, third, unread_rpc, hosts_seen = [], set(), set(), 0, 0, {}
    for index, method, url, code, said, path, parsed, masked in _calls(text):
        shape = masked or path
        outside = _outside(url, hosts, hosts_seen)
        if parsed and not outside:  # (before the probes are left out: observed_endpoints keeps api-probe's calls too)
            observed.update(_observed(method, masked, code, names.get(index)))
        refused = code.startswith("4")  # the server said no: the call changed nothing
        if (method, code) in probed:
            probe_key = (method, _sent_url(_safe(url)), code)
            if probes[probe_key]:  # one log line for each probe: the page's own calls stay
                probes[probe_key] -= 1
                if not probes[probe_key]:
                    del probes[probe_key]
                continue
        if outside:
            third += code == "FAILED" or int(code) >= 400
            continue
        if method == "GET":  # a POST many times is a user (or a test) saving records, not a fetch loop
            q = core.route_key(url)[1] if parsed and ("?" in url or "#" in url) else ""
            loops.setdefault((method, shape, q), [0, index])[0] += 1
        findings = checked.get(index)  # what body-check saw in its body
        rpc = bool(RPC_PATH.search(path))
        # every GraphQL operation shares one method and path: a check settles its own call, and the operation's name
        # (when body-check read it) is part of what the call is called
        url_op, url_mut = _url_operation(url) if (rpc and method == "GET") else ("", None)
        op_name = names.get(index) or url_op
        op = f"#{op_name}" if op_name else ""
        otel = method == "POST" and bool(TELEMETRY_PATH.search(path))
        is_get_mutation = rpc and method == "GET" and (kinds.get(index) == "mutation" or url_mut is True)
        if otel:  # no app data: listed apart, never a body to read (found live: 15 of them listed as writes)
            telemetry[f"{method} {shape}"] = telemetry.get(f"{method} {shape}", 0) + 1
        # a sign-in shape is no data change (a write elsewhere under an auth-named path is); a profile call is (its
        # body stays unread)
        elif (method in probe.API_WRITES or is_get_mutation) and not probe.sign_in_call(method, path, op_name):
            if rpc and index not in kinds and not is_get_mutation:
                unread_rpc += 1
            elif not rpc or is_get_mutation or kinds[index] in ("mutation", "unknown"):
                call = f"{method} {path + op if rpc else shape}"
                writes[call] = writes.get(call, 0) + 1
                if not refused:
                    changing[call] = changing.get(call, 0) + 1
        if index in checked and not rpc:
            checked_shapes.add((method, shape))
        same = (method, shape, code)
        if index in checked or index in gone:  # gone: nothing more to read, and no verdict
            settled.add(same)
        elif code != "FAILED" and not otel:  # body-check's list: one body per shape and status, every GraphQL call
            turn = (2 if int(code) >= 500 else 3) if int(code) >= 400 else 0 if rpc else 1
            if (turn != 1 or method in probe.API_WRITES) and not probe.credential_call(path, names.get(index, "")):
                todo.setdefault(same if turn else index, (turn, index, method, path))
        if code == "FAILED" or int(code) >= 400:
            status = code if code != "FAILED" else f"FAILED {said}".strip()
            g = groups.setdefault((method, shape + op, status, None), [0, index, path + op, set(), []])
            g[0], _ = g[0] + 1, g[3].add(path)
            if findings and not g[4]:  # the request to read is the first whose body showed it
                g[1], g[2] = index, path + op
            g[4] += [x for x in findings or () if x not in g[4]]
        elif findings:
            g = groups.setdefault(
                (method, shape + op, code, f" [{'; '.join(findings)}]"), [0, index, path + op, set(), []]
            )
            g[0], _ = g[0] + 1, g[3].add(path)
        elif index not in checked and index not in gone and not otel:
            seen_2xx.append((method, path, shape, index, op_name))
    found = _grouped(groups)
    for (method, shape, q), (n, index) in loops.items():
        if n >= STORM_CALLS:
            loop_path = _safe(f"{shape}?{q}" if q else shape)
            found[f"{method} {loop_path} ×{n} (the same call {n} times: a request loop?)"] = [
                (method, _safe(shape)),
                1,
                index,
            ]
    _console_errors(run_dir, slug, probe_failed, found)
    return _Scan(
        found=found,
        third_party=third,
        seen_2xx=seen_2xx,
        checked_shapes=checked_shapes,
        unchecked=[
            (i, m, _safe(p))
            for _, i, m, p in sorted((v for k, v in todo.items() if k not in settled), key=lambda x: x[0])
        ],
        writes=_counted(writes),
        changing=_counted(changing),
        telemetry=_counted(telemetry),
        unread_rpc=unread_rpc,
        observed=frozenset(observed),
    )


def triage_signals(run_dir, slug, run, hosts=None, log=None) -> Triage:
    """The Triage of a page's files. Its `writes` are the app calls that change data (a POST, PUT, PATCH or DELETE, and
    a GraphQL or RPC call only once body-check read it as a mutation; never a sign-in call or the page's own
    OpenTelemetry export, which is `telemetry`), `changing` the writes that can have changed data (not one the server
    refused with a 4xx, and with the writes the explorer's own `qa-mem api-probe` sent), `observed` every app call
    (api-probe's too) as observed_endpoints keeps it, and `app` the signals from the page's request and console logs and bodies file (what `qa-mem body-check` found in the bodies the
    explorer read): failed requests (4xx, 5xx, FAILED), a 2xx whose body was an error envelope, an HTML page or a leak, a
    call made STORM_CALLS+ times (a request loop), and console errors, each once (a call on several records once, by its
    shape: _grouped; console errors that differ only by an id once), minus those the run JSON or a bug draft
    names (a request by its method and path, a message by its first 60 characters), and minus the requests the
    explorer's own `qa-mem api-probe` sent (its probes file). A leak signature (stack trace, SQL
    error) in a body or a console message is added to the signal in brackets. A failed request to a host outside
    allowedHosts (a CDN, map tiles) is only counted. "Failed to load resource" lines repeat the requests log and are
    skipped. `suspect_200` is up to SUSPECT_200_SHOWN 2xx calls nobody has checked or named whose body the log can't show
    (GraphQL and RPC calls, then writes, never login, session or token paths): the explorer reads their bodies while the
    browser is open. hosts: allowedHosts (None: the config's; empty: every host is the app's). log: the request log's
    text, read already."""
    s = _scan(run_dir, slug, hosts, log)
    drafts = "".join(map(results.read_text, sorted((Path(run_dir) / "bugs").glob("*.md"))))
    named = (json.dumps(run, ensure_ascii=False) + drafts).lower()  # a console message: any mention in the run
    # a failed request: bugs, notes, non-PASS cases and drafts only; a passing fact or locator that mentions the path
    # (`POST /form saves the zone`) must not hide `POST /form → 500`
    cases = [c for c in results.entries(run, "cases") if core.case_status(c.get("status")) != "PASS"]
    explains = (
        json.dumps([results.entries(run, "bugs"), run.get("notes"), cases], ensure_ascii=False) + drafts
    ).lower()
    # a message as the run JSON text holds it too: a `"` or `\` in a note is escaped there
    explained = lambda w: (
        _names_request(explains, *w)
        if isinstance(w, tuple)
        else w.lower() in named or json.dumps(w, ensure_ascii=False)[1:-1].lower() in named
    )
    rank = lambda c: 0 if RPC_PATH.search(c[1]) else 1
    suspects: dict[tuple[str, str], str] = {}
    for method, path, shape, index, _op in sorted(
        (
            c
            for c in s.seen_2xx
            if (RPC_PATH.search(c[1]) or c[0] in probe.API_WRITES) and not probe.credential_call(c[1], c[4])
        ),
        key=rank,
    ):
        key = (method, shape)
        if key in s.checked_shapes or key in suspects:
            continue
        if not explained((method, _safe(path))):
            suspects[key] = index
            if len(suspects) >= SUSPECT_200_SHOWN:
                break
    return Triage(
        app=[(key, n, index) for key, (what, n, index) in s.found.items() if not explained(what)],
        third_party=s.third_party,
        suspect_200=[(_safe(f"{method} {shape}"), index) for (method, shape), index in suspects.items()],
        unchecked=s.unchecked,
        writes=s.writes,
        changing=s.changing,
        telemetry=s.telemetry,
        unread_rpc=s.unread_rpc,
        observed=s.observed,
    )


def triage_lines(t, run_dir, slug, quiet=False):
    """What `finish` prints of a triage_signals result: the app signals no bug explains (SEVERE,
    CLIENT 4xx, OTHER), the SUSPECT 200 calls still unread, and how many third-party signals were left out. quiet: only
    the blocks that need judgement (no "no unexplained app signals" line, no third-party count)."""
    import shlex

    d = shlex.quote(str(run_dir))
    groups = (
        ("severe", "SEVERE (5xx, failed requests, a 200 with an error body, a leak)"),
        ("client", "CLIENT 4xx"),
        ("other", "OTHER (request loops, console errors)"),
    )
    lines = ["- " + (f"#{i} " if i else "") + key + (f" (×{n})" if n > 1 else "") for key, n, i in t.app]
    sev = [signal_severity(key) for key, _, _ in t.app]
    out = []
    if lines:
        out.append(
            "APP SIGNALS NO BUG EXPLAINS YET (while the browser is open, read a body with `playwright-cli -s=qa "
            f"response-body <#> | qa-mem body-check {d} --slug {slug} <#>`; a real failure is a bug, a known one goes in "
            "notes by method and path):\n"
            + "\n".join(
                f"{title}:\n" + "\n".join(line for line, v in zip(lines, sev, strict=True) if v == kind)
                for kind, title in groups
                if kind in sev
            )
        )
    elif not quiet:
        out.append("no unexplained app signals")
    if t.suspect_200:
        out.append(
            "SUSPECT 200 (a 200 can still be a failure the log can't show; read each body once, while the browser is "
            f"open: `playwright-cli -s=qa response-body <#> | qa-mem body-check {d} --slug {slug} <#>`, "
            f"or all of them: `qa-mem body-check {d} --slug {slug} --all`):\n"
            + "\n".join(f"- #{i} {call}" for call, i in t.suspect_200)
        )
    if t.third_party and not quiet:
        out.append(f"{t.third_party} third-party signal(s) left out (hosts outside allowedHosts)")
    return out


def counted(calls):
    """The calls of [(call, count)] on one line, each with its count when it was sent more than once."""
    return "; ".join(call + (f" (×{n})" if n > 1 else "") for call, n in calls)


def writes_lines(t, run_dir, slug):
    """The WRITES SENT and TELEMETRY lines of a triage_signals result, and how many GraphQL calls nobody read yet. The
    browser's request list leaves out a page load that answered, so a form posted that way is not in it."""
    import shlex

    sent = [f"- {call}" + (f" (×{n})" if n > 1 else "") for call, n in t.writes]
    lines = [
        "WRITES SENT (the fetch and XHR calls of this run that change data):\n" + "\n".join(sent)
        if sent
        else "WRITES SENT: none (fetch and XHR calls; a form posted as a page load is not listed)"
    ]
    if t.telemetry:
        lines.append("TELEMETRY (the page's own traces, metrics and logs: no app data): " + counted(t.telemetry))
    if t.unread_rpc:
        lines.append(
            f"{t.unread_rpc} GraphQL or RPC calls not read yet (a query or a mutation?): `qa-mem body-check "
            f"{shlex.quote(str(run_dir))} --slug {slug} --all` reads them while the browser is open"
        )
    return lines


def signal_baseline(con=None):
    """{(page, kind, key): (status, runs seen, first run)} from the memory DB: `con` when the caller has it open, else
    opened read-only here; {} without one (the report renders without a DB too)."""
    import sqlite3

    try:
        own = con is None
        con = core.connect_ro() if own else con
        if con is None:
            return {}
        try:
            return {
                (r[0], r[1], r[2]): (r[3], r[4], r[5])
                for r in con.execute("SELECT page, kind, sig_key, status, seen_runs, first_run FROM signals")
            }
        finally:
            if own:
                con.close()
    except sqlite3.Error:
        return {}


def _read_only(call, read_only):
    """Whether a call of triage_signals' `changing` is one of read_only_calls: by its method and path. Never a GraphQL or
    RPC call (it is there because its body showed a mutation)."""
    method, _, path = call.partition(" ")
    return not RPC_PATH.search(path) and (method, path.lower()) in read_only


def run_changes(run_dir, name, run, hosts=None, triaged=None):
    """What the run of run file `name` changed in the app, for the report, the audit and the stop check: {"allowed": the
    MAY CHANGE lines its brief gave ([]: nothing), "said": its own `changes`, "calls": [(call, count)] that can have
    changed data as its saved request log shows (triage_signals' `changing`, less the calls its notes name read-only:
    _read_only), "unread": the GraphQL and RPC calls nobody read, "unapproved_said": the lines of `changes` made under
    no approval, "earlier": what an earlier attempt whose change the file keeps was approved, when not the same,
    "unapproved": it was allowed nothing and says or shows a change}. A change an earlier attempt made is judged by
    what that attempt was approved (`change_approvals`, results.carry_prior): `may_change` is asked anew at every run.
    None for a run whose brief has no MAY CHANGE block (one from before the rule, or an older version's locators run): it was promised
    nothing, and nothing is held against it. The request log is the explorer's own file, and a form posted as a page
    load is not in it: what it shows is no proof that nothing else was changed."""
    slug = run_folder.slug_of(name)
    allowed = brief_format.may_change(results.read_text(run_folder.brief(run_dir, slug)))
    if allowed is None:
        return None
    t = triaged if triaged is not None else triage_signals(run_dir, slug, run, hosts)  # the report's, once a run
    read_only = read_only_calls(run.get("notes"))
    calls = [(call, n) for call, n in t.changing if not _read_only(call, read_only)]
    lines = run["changes"] if isinstance(run.get("changes"), list) else []
    made = run["change_approvals"] if isinstance(run.get("change_approvals"), dict) else {}
    under = [(x, made[x] if isinstance(made.get(x), list) else allowed) for x in lines if isinstance(x, str)]
    unapproved = workspace.plain_lines([x for x, ok in under if not ok])
    return {
        "allowed": allowed,
        "said": workspace.plain_lines(lines),
        "calls": calls,
        "unread": t.unread_rpc,
        "unapproved_said": unapproved,
        "earlier": list(dict.fromkeys(tuple(ok) for x, ok in under if ok != allowed)),
        "unapproved": bool(unapproved) or (not allowed and bool(calls)),
    }


def _ignored(key, page, baseline):
    """Whether the user ignored app signal `key` on `page` (`qa-mem signals ignore`): the baseline's status."""
    return (baseline or {}).get((page, *(signal_key(key) or ("", ""))), (None,))[0] == "IGNORED"


def _page_of(run):
    target = str(run.get("target") or "")
    return core.norm_route(target) if target.startswith(("/", "http", "#")) else "*"


def drop_ignored(t, run, baseline=None):
    """triage_signals' result `t` without the app signals the user ignored on the run's page, as run_signals and the
    report leave them out: `finish` asks for no judgement on them (found by the perf review: each
    such signal bounced `finish` once more). baseline: signal_baseline() (None: read it)."""
    baseline = signal_baseline() if baseline is None else baseline
    page = _page_of(run)
    return Triage(**{**vars(t), "app": [x for x in t.app if not _ignored(x[0], page, baseline)]})


def run_signals(run_dir, name, run, hosts=None, baseline=None, triaged=None):
    """([(signal, count)], third-party count) of run file `name` (triage_signals, or `triaged`, its result the report
    computed once). With the memory's baseline: a signal the user ignored is left out, one first seen in this run is
    marked [NEW], one seen before says in how many runs."""
    t = triaged if triaged is not None else triage_signals(run_dir, run_folder.slug_of(name), run, hosts)
    page = _page_of(run)
    out = []
    for key, n, _ in t.app:
        status, runs, first = (baseline or {}).get((page, *(signal_key(key) or ("", ""))), (None, 0, None))
        if status == "IGNORED":
            continue
        out.append(
            (
                "[NEW] " + key
                if first is not None and first == str(run.get("run_id"))
                else key + (f" (seen in {runs} runs)" if runs >= 2 else ""),
                n,
            )
        )
    return out, t.third_party
